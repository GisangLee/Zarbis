"""FastAPI 서버: 음성 파이프라인을 돌리고 상태/결과를 WebSocket(/ws)으로 클라이언트에 알린다.

Hey Jarvis → "Yes Sir" → 녹음 → faster-whisper 받아쓰기 → claude -p (+ /mcp 도구) → 음성 답변 + 자막
"""

import asyncio
import json
import logging
import os
from pathlib import Path
import platform
import re
import subprocess
import threading
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect

from . import claude_cli, events, fastpath, guard, notify, routines, telegram, tts, usage
from .guard import Guard
from .tools import mcp
from .mic import Mic
from . import speaker as speaker_mod
from .speaker import SpeakerVerifier
from .stt import Transcriber

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")
log = logging.getLogger("jarvis")
routines.register_tools()  # 하루 루틴 설정 도구 (daily_routine)

clients: set[WebSocket] = set()
BOOT_ID = f"{time.time():.0f}"  # 자비스가 켜질 때마다 바뀜 (배포 = 다시 켜짐)
state: dict = {"status": "starting"}  # 새로 연결된 클라이언트에 보낼 마지막 상태
latest: dict[str, dict] = {}  # 위젯 데이터(system/weather/music) 최신값: 새 클라이언트에 바로 보낸다


async def broadcast(event: dict) -> None:
    msg = json.dumps(event, ensure_ascii=False)
    for ws in list(clients):
        try:
            await ws.send_text(msg)
        except Exception:
            clients.discard(ws)


CONVERSATION_TIMEOUT = 180  # 이 시간 안에 다시 부르면 이전 대화를 이어간다 (초)
FOLLOW_UP_SECONDS = float(os.environ.get("JARVIS_FOLLOW_UP_SECONDS", "8"))  # 대답 후 계속 듣는 시간
QUIZ_SECONDS = 25  # 퀴즈 답을 기다리는 시간

# 대화 모드에서 이 말만 하면 Claude를 부르지 않고 대화를 마친다
END_PHRASES = {
    "됐어", "됐어요", "그만", "그만해", "끝", "대화 끝", "알겠어", "알겠어요", "오케이", "괜찮아",
    "고마워", "고마워요", "고맙습니다", "감사합니다", "수고했어", "잘 자", "잘자",
    "thanks", "thank you", "stop", "that's all", "never mind",
}


def _is_end_phrase(text: str) -> bool:
    return re.sub(r"[^\w\s']", "", text).strip().lower() in END_PHRASES


def run_pipeline(loop: asyncio.AbstractEventLoop, stop: threading.Event) -> None:
    def emit(type_: str, **data) -> None:
        event = {"type": type_, "ts": time.time(), **data}
        if type_ == "status":
            state["status"] = data["status"]
        if type_ in ("timers",):  # 새로 접속한 화면에도 보여 줄 상태
            latest[type_] = event
        asyncio.run_coroutine_threadsafe(broadcast(event), loop)

    def subtitle(i: int, s: str) -> None:
        if i == 0:
            emit("status", status="speaking")
        emit("subtitle", index=i, text=s)

    events.set_emitter(emit)  # 도구(타이머 알림 등)도 화면에 이벤트를 보낼 수 있게
    stt = Transcriber()
    telegram.transcribe = stt.transcribe  # 텔레그램 음성 메시지 받아쓰기
    from . import remote
    remote.transcribe = stt.transcribe  # 휴대폰 웹앱 누르고 말하기
    telegram.on_pair_code = lambda c: c and emit("notice", text=f"텔레그램 연결 코드 {c}")

    def speak_when_free(text: str) -> None:
        """루틴 브리핑: 대화 중이면 끝날 때까지 기다렸다가 (최대 2분) 말한다."""
        for _ in range(120):
            if state["status"] == "listening":
                break
            time.sleep(1)
        else:
            return
        emit("status", status="speaking")
        tts.speak(text, on_sentence=lambda i, s: emit("subtitle", index=i, text=s))
        emit("subtitle", index=-1, text="")
        emit("status", status="listening")

    notify.speak = speak_when_free
    def _is_home() -> bool:
        from . import presence
        return presence.load()["state"] != "away"
    notify.is_home = _is_home
    notify.push = telegram.send
    from . import mailbrain
    mailbrain.register()  # 메일 분류·요약, 결제 가계부
    from . import dockerwatch, loginwatch, subs
    subs.register()         # 구독료 인상·무료 체험 종료
    loginwatch.register()   # 낯선 로그인·비밀번호 변경
    dockerwatch.register_tools()
    from . import selfcheck
    selfcheck.register_tools()  # 자가 점검
    from . import calguard
    calguard.register_tools()  # 일정 충돌 경고
    from . import filescan
    filescan.register_tools()  # 다운로드 파일 백신 검사
    from . import docindex
    docindex.register_tools()  # 개인 자료 검색
    from . import brain, devwork, diary, manuals, market, studio, study, verify
    devwork.register_tools()  # 개발 작업 맡기기
    studio.register_tools()  # 프로젝트 공정 (기획~운영 배포)
    threading.Thread(target=lambda: (devwork.startup(), studio.startup()), daemon=True).start()
    market.register_tools()  # 환율·주식
    manuals.register_tools()  # 가전 설명서
    diary.register_tools()  # 대화 일기
    study.register_tools()  # 자료 요약·퀴즈
    verify.register_tools()  # 답변 정확도
    fastpath.sleep_hook = routines.sleep_mode
    usage.notify_hooks[:] = [lambda t: emit("notice", text=t), telegram.notify]
    speaker = SpeakerVerifier()
    if speaker.active:
        log.info("speaker verification on")
    else:
        log.warning("speaker verification: %s", "OFF (JARVIS_SPEAKER_VERIFY=0)" if not speaker_mod.ENABLED
                    else "no voiceprint — all commands ignored. Run: uv run python -m jarvis.speaker enroll")
    tts.prepare_yes_sir()
    session_id: str | None = None
    last_talk = 0.0
    in_conversation = False  # 대답 후 웨이크워드 없이 계속 듣는 중

    def correct(timeout: float) -> None:
        """검증에서 틀린 것이 나왔으면 정정해 말한다."""
        fix = verify.wait(session_id, timeout)
        if fix:
            emit("status", status="speaking")
            emit("answer", text=fix)
            tts.speak(fix, on_sentence=subtitle)
            emit("subtitle", index=-1, text="")

    with Mic() as mic:
        while not stop.is_set():
            if in_conversation:
                # 대화 모드: 신호음 → 바로 듣기. 일정 시간 조용하면 대기 상태로
                tts.chime_listen()
                mic.flush()
                emit("status", status="followup")
                audio = mic.record_utterance(start_timeout=QUIZ_SECONDS if study.pending() else FOLLOW_UP_SECONDS)
            else:
                emit("status", status="listening")
                score = mic.wait_for_wake(stop.is_set)
                if score is None:
                    break
                ok, sim = speaker.verify(mic.wake_audio, wake=True)
                if not ok:
                    # 다른 사람 목소리: 대답하지 않고 조용히 무시
                    log.info("wake ignored: not the owner (similarity %.2f)", sim)
                    emit("rejected", stage="wake", similarity=round(sim, 2))
                    mic.flush()
                    continue
                if not clients and os.environ.get("JARVIS_SERVICE") == "1":
                    # 화면 창을 닫아 둔 상태에서 불렀으면 화면을 다시 띄운다 (대답은 그대로 진행)
                    threading.Thread(target=open_hud, daemon=True).start()
                emit("status", status="responding", score=score)
                brain.warm()  # 기억 검색 준비
                tts.say_yes_sir()
                mic.flush()  # "Yes Sir" 소리가 녹음되지 않도록
                emit("status", status="recording")
                audio = mic.record_utterance()

            if audio is None:
                if in_conversation:
                    correct(8)  # 늦게 끝난 검증: 대화가 조용해졌을 때 말한다
                in_conversation = False
                continue

            ok, sim = speaker.verify(audio)
            if not ok:
                log.info("command ignored: not the owner (similarity %.2f)", sim)
                emit("rejected", stage="command", similarity=round(sim, 2))
                continue  # 대화 모드면 계속 듣고, 아니면 웨이크워드 대기로

            emit("status", status="transcribing")
            text = stt.transcribe(audio)
            log.info("heard: %r", text)
            if not text:
                continue  # 대화 모드면 다시 듣는다
            events.next_turn()
            emit("transcript", text=text)

            if in_conversation and _is_end_phrase(text):
                study.stop()
                tts.speak("네, 필요하시면 다시 불러 주세요.", on_sentence=subtitle)
                emit("subtitle", index=-1, text="")
                in_conversation = False
                mic.flush()
                continue

            # 짧고 분명한 명령은 Claude 없이 바로 (한도 절약, 한도에 걸려도 동작)
            quick = fastpath.handle(text)
            if quick:
                log.info("fastpath: %r", quick)
                emit("status", status="speaking")
                tts.speak(quick, on_sentence=subtitle)
                emit("answer", text=quick)
                emit("subtitle", index=-1, text="")
                last_talk = time.time()
                mic.flush()
                in_conversation = True
                continue

            if time.time() - last_talk > CONVERSATION_TIMEOUT and not study.pending():
                session_id = None  # 오래 지났으면 새 대화
            emit("status", status="thinking")
            # 글자가 오는 대로 문장 단위로 바로 읽는다
            speech = tts.SpeechStream(on_sentence=subtitle)
            try:
                answer, session_id = claude_cli.ask(text, session_id, on_text=speech.feed,
                                                    on_message_end=speech.flush,
                                                    on_tool=lambda name: emit("tool", name=name))
            except claude_cli.ClaudeLimited as e:
                log.warning("claude limited until %s", e.until)
                speech.feed(fastpath.limited_reply(usage._when(e.until) if e.until else "잠시 뒤"))
                answer = ""
            except Exception as e:
                log.exception("claude failed")
                emit("error", text=f"Claude 호출 실패: {e}")
                speech.feed(_failure_speech(str(e)))
                answer = ""
            finally:
                speech.close()  # 다 읽을 때까지 기다림
            last_talk = time.time()

            log.info("answer: %r", answer)
            if answer:
                emit("answer", text=answer)
            if answer:
                correct(1.5)  # 읽는 동안 검증이 끝났으면 바로 정정
            emit("subtitle", index=-1, text="")  # 자막 지우기
            mic.flush()  # 말하는 동안 쌓인 소리(자기 목소리)는 버린다
            in_conversation = True


def _failure_speech(err: str) -> str:
    """Claude 호출 실패를 사용자가 알아듣게 말로 바꾼다."""
    import re
    low = err.lower()
    if "limit" in low or "usage" in low:
        m = re.search(r"resets\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)", low)
        if m:
            h, mi, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
            when = f"{'오전' if ap == 'am' else '오후'} {h}시" + (f" {mi}분" if mi else "")
            return f"지금 Claude 사용 한도에 걸려서 대답할 수 없어요. {when}에 다시 쓸 수 있어요."
        return "지금 Claude 사용 한도에 걸려서 대답할 수 없어요. 잠시 뒤에 다시 불러 주세요."
    if "login" in low or "auth" in low or "401" in low:
        return "Claude 로그인이 풀렸어요. 터미널에서 claude auth login 으로 다시 로그인해 주세요."
    if "timeout" in low or "timed out" in low:
        return "대답을 만드는 데 너무 오래 걸려서 멈췄어요. 다시 한 번 말씀해 주세요."
    return "죄송합니다. 답변을 가져오지 못했습니다."


async def _publish(type_: str, data: dict) -> None:
    event = {"type": type_, "ts": time.time(), **data}
    latest[type_] = event
    if clients:
        await broadcast(event)


def _system_stats(prev: dict) -> dict:
    import platform
    import psutil
    battery = psutil.sensors_battery()
    disk = psutil.disk_usage("C:\\" if platform.system() == "Windows" else "/")
    net = psutil.net_io_counters()
    now = time.time()
    dt = max(now - prev.get("t", now - 1), 0.1)
    stats = {
        "cpu": psutil.cpu_percent(None), "ram": psutil.virtual_memory().percent,
        "disk_used": round(disk.percent, 1), "disk_free_gb": round(disk.free / 1e9, 1),
        "disk_total_gb": round(disk.total / 1e9),
        "battery": round(battery.percent) if battery else None,
        "charging": battery.power_plugged if battery else None,
        "up_kbs": round((net.bytes_sent - prev.get("sent", net.bytes_sent)) / dt / 1024, 1),
        "down_kbs": round((net.bytes_recv - prev.get("recv", net.bytes_recv)) / dt / 1024, 1),
        "uptime_h": round((now - psutil.boot_time()) / 3600, 1),
        "processes": len(psutil.pids()),
    }
    prev.update(t=now, sent=net.bytes_sent, recv=net.bytes_recv)
    try:
        from . import selfcheck
        stats["health"] = selfcheck.health()
    except Exception:
        pass
    return stats


async def widgets() -> None:
    """화면 위젯: 마이크 스펙트럼(12fps), 시스템 상태(2초), 재생 곡(1.5초), 날씨(15분)."""
    from . import location, presence
    from .mic import meter
    from .tools import deepwatch, google, korea, netguard, phone, report, spotify

    prev: dict = {}
    last_meter = last_sys = last_music = last_weather = last_today = 0.0
    last_guard = time.time() - 150  # 시작 30초 뒤 첫 감시
    guard_task: asyncio.Task | None = None
    last_deep = last_brief_check = last_call_check = last_presence = 0.0
    last_mail = 0.0
    mail_task = None
    last_feed = 0.0
    feed_task = None
    last_self = time.time() - 30  # 켜지고 30초 뒤 첫 빠른 점검
    self_task = None
    self_started = False
    last_cal = time.time() - 1740  # 켜지고 1분 뒤 첫 확인, 이후 30분마다
    cal_task = None
    last_scan = 0.0
    scan_task = None
    last_diary = time.time() - 480  # 켜지고 2분 뒤, 이후 10분마다 (끝난 날의 요약이 없을 때만 일함)
    last_studio = time.time() - 30  # 켜지고 30초 뒤부터 1분마다
    studio_task = None
    last_market = 0.0
    market_task = None
    last_docker = 0.0
    docker_task = None
    last_doc = time.time() - 540  # 켜지고 1분 뒤 이어서 색인, 이후 10분마다 시각 확인 (03시)
    doc_started = False
    brief_task: asyncio.Task | None = None

    def on_arrive() -> None:
        """귀가: 외출 중 켠 것 정리 → (대기 중이 되면) 인사와 브리핑."""
        d = presence.load()
        away_since = d.get("changed_at", 0)
        # changed_at 은 이미 '귀가 시각'으로 바뀌었으므로, 외출 시작은 보안 기록에서 찾는다
        lv = [e for e in guard.recent(72, limit=500) if e["kind"] == "presence" and e["title"] == "외출"]
        if lv:
            away_since = lv[-1]["ts"]
        presence.arrive_actions()
        if not d.get("greet", True):
            return
        text = presence.briefing(away_since)
        for _ in range(120):  # 대화 중이면 끝날 때까지 기다림 (최대 2분)
            if state["status"] == "listening":
                break
            time.sleep(1)
        else:
            return
        events.emit("notice", text="WELCOME HOME")
        events.emit("status", status="speaking")
        tts.speak(text, on_sentence=lambda i, s: events.emit("subtitle", index=i, text=s))
        events.emit("subtitle", index=-1, text="")
        events.emit("status", status="listening")

    def on_leave() -> None:
        presence.leave_actions()
        threading.Thread(target=routines.rain_alert_on_leave, daemon=True).start()

    def on_arrive_detected() -> None:
        """휴대폰으로 감지된 귀가: 환영 전화 먼저. 통화 중에 Mac 스피커로 브리핑하면 통화 AI가
        그 소리를 사람 말로 착각해 말을 멈추므로, 화면 브리핑은 통화가 끝난 뒤에 한다."""
        r = phone.welcome_call()
        if r:
            log.info("welcome call: %s", {k: r.get(k) for k in ("ok", "status", "skipped", "error")})
            if r.get("callId"):
                events.emit("notice", text="WELCOME HOME · 전화 브리핑 중")
                log.info("welcome call ended: %s", phone.wait_call(r["callId"], 300))
        on_arrive()

    presence.hooks.update(arrive=on_arrive, leave=on_leave, arrive_detected=on_arrive_detected)

    def morning_brief() -> None:
        """아침: 보안 점검(+보고 전화) → 기상 브리핑(날씨·일정·할 일·메일 + 보안 요약).
        집이면 말로, 외출 중이면 텔레그램으로."""
        data = None
        if report.due():
            report.mark_done()
            data = report.build(24, full=True)
            threading.Thread(target=phone.security_report_call, args=(data,), daemon=True).start()  # 보고 직후 전화
        if routines.morning_due():
            routines.run_morning(("밤사이 보안 점검 결과예요. " + data["speech"]) if data else "")
            return
        if data is None or state["status"] != "listening":
            return  # 그사이 대화가 시작됐으면 말하지 않음 (화면·파일에는 남아 있음)
        events.emit("status", status="speaking")
        tts.speak("좋은 아침이에요. 밤사이 보안 점검 결과를 알려 드릴게요. " + data["speech"],
                  on_sentence=lambda i, s: events.emit("subtitle", index=i, text=s))
        events.emit("subtitle", index=-1, text="")
        events.emit("status", status="listening")
    weather_place = None  # 날씨 위젯이 마지막으로 쓴 위치 이름
    while True:
        now = time.time()
        try:
            if clients and meter["t"] > last_meter:
                last_meter = meter["t"]
                await broadcast({"type": "audio", "level": meter["level"], "bands": meter["bands"],
                                 "pitch": meter["pitch"]})
            if now - last_sys >= 2:
                last_sys = now
                await _publish("system", _system_stats(prev))
            if now - last_music >= 1.5:
                last_music = now
                info = await asyncio.to_thread(spotify.track_info)
                await _publish("music", info or {"playing": False, "title": ""})
            here = location.here_name()
            if now - last_weather >= 900 or here != weather_place:  # 15분마다, 또는 위치가 바뀌면
                last_weather, weather_place = now, here
                w = await asyncio.to_thread(korea.get_weather, "", 3)
                if isinstance(w, dict):
                    await _publish("weather", w)
            if now - last_today >= 300 or google.dirty.is_set():  # 오늘 할 일·일정: 5분마다, 바뀌면 바로
                last_today = now
                google.dirty.clear()
                try:
                    board = await asyncio.to_thread(google.today_board)
                except Exception as e:
                    board = {"connected": False, "error": str(e)[:200]}
                await _publish("today", board)
            if now - last_deep >= 60:  # 관리자 감시 모드 패킷 분석: 1분마다
                last_deep = now
                asyncio.create_task(asyncio.to_thread(deepwatch.analyze))
            if now - last_feed >= 60 and (feed_task is None or feed_task.done()):  # 휴대폰 문자·금융 알림
                last_feed = now
                from . import phonefeed
                feed_task = asyncio.create_task(asyncio.to_thread(phonefeed.poll))
            if now - last_mail >= 60 and (mail_task is None or mail_task.done()):  # 메일 감시 (실제 조회는 10분마다)
                last_mail = now
                from . import mailwatch
                mail_task = asyncio.create_task(asyncio.to_thread(mailwatch.scan))
            if now - last_self >= 60 and (self_task is None or self_task.done()):  # 자가 점검 (07:00 전체, 1시간마다 빠르게)
                last_self = now
                from . import selfcheck
                self_task = asyncio.create_task(asyncio.to_thread(selfcheck.tick, not self_started))
                self_started = True
            if now - last_cal >= 1800 and (cal_task is None or cal_task.done()):  # 일정 충돌 경고: 30분마다
                last_cal = now
                from . import calguard
                cal_task = asyncio.create_task(asyncio.to_thread(calguard.tick))
            if now - last_scan >= 60 and (scan_task is None or scan_task.done()):  # 다운로드 백신 검사: 1분마다
                last_scan = now
                from . import filescan
                scan_task = asyncio.create_task(asyncio.to_thread(filescan.tick))
            if now - last_doc >= 600:  # 개인 자료 색인 (별도 프로세스)
                last_doc = now
                from . import docindex
                asyncio.create_task(asyncio.to_thread(docindex.tick, not doc_started))
                doc_started = True
            if now - last_diary >= 600:
                last_diary = now
                from . import diary
                asyncio.create_task(asyncio.to_thread(diary.tick))
                from . import brain
                asyncio.create_task(asyncio.to_thread(brain.tick))  # 새 대화에서 주인에 대한 사실을 배운다
            if now - last_studio >= 60 and (studio_task is None or studio_task.done()):  # 프로젝트 공정 이어 가기
                last_studio = now
                from . import studio
                studio_task = asyncio.create_task(asyncio.to_thread(studio.tick))
            if now - last_market >= 60 and (market_task is None or market_task.done()):  # 시세 알림 (걸어 둔 게 있을 때만)
                last_market = now
                from . import market
                market_task = asyncio.create_task(asyncio.to_thread(market.tick))
            if now - last_docker >= 60 and (docker_task is None or docker_task.done()):  # Docker 감시 (켜져 있을 때만)
                last_docker = now
                from . import dockerwatch
                docker_task = asyncio.create_task(asyncio.to_thread(dockerwatch.tick))
            if now - last_call_check >= 60:  # 일정 N분 전 전화: 1분마다 확인
                last_call_check = now
                asyncio.create_task(asyncio.to_thread(phone.event_reminder_tick))
            if now - last_brief_check >= 60 and (brief_task is None or brief_task.done()):  # 아침 보안 보고
                last_brief_check = now
                if state["status"] == "listening" and (report.due() or routines.morning_due()):
                    brief_task = asyncio.create_task(asyncio.to_thread(morning_brief))
                elif routines.evening_due():  # 취침 30분 전 저녁 정리
                    brief_task = asyncio.create_task(asyncio.to_thread(routines.run_evening))
            if now - last_presence >= 30:  # 귀가·외출 감지: 30초마다
                last_presence = now
                asyncio.create_task(asyncio.to_thread(presence.tick))
                pd = presence.load()
                if pd["phone_mac"]:  # 화면 머리줄의 HOME / AWAY 표시 (새로 연결한 화면에도 보이게)
                    await _publish("presence", {"state": pd["state"],
                                                "since": time.strftime("%H:%M", time.localtime(pd["changed_at"] or now))})
            if now - last_guard >= 60 and (now - last_guard >= 180 or presence.load()["state"] == "away") and (guard_task is None or guard_task.done()):  # 보안 감시: 3분마다
                last_guard = now
                guard_task = asyncio.create_task(asyncio.to_thread(netguard.monitor_tick))
        except Exception:
            log.exception("widget update failed")
        await asyncio.sleep(0.08)


async def _open_hud_if_needed() -> None:
    """운영 서비스로 켜졌을 때(로그인 직후) 화면이 아무 데도 안 열려 있으면 자비스 창을 연다.
    오류로 재시작된 경우에는 이미 열린 화면이 다시 붙으므로 새 창을 띄우지 않는다."""
    if os.environ.get("JARVIS_OPEN_HUD") != "1":
        return
    await asyncio.sleep(25)
    if clients:
        return
    await asyncio.to_thread(open_hud)


_hud_opened_at = 0.0


def open_hud() -> None:
    """자비스 화면 창을 연다 (Chrome 앱 창, 없으면 기본 브라우저). 20초 안에 다시 부르면 무시."""
    global _hud_opened_at
    import shutil
    if time.time() - _hud_opened_at < 20:
        return
    if platform.system() != "Windows" and not shutil.which("open"):
        return
    _hud_opened_at = time.time()
    url = "http://localhost:3000"
    chrome = "/Applications/Google Chrome.app"
    if os.path.exists(chrome):
        # 자비스 전용 Chrome 프로필: 평소 쓰는 Chrome과 따로 떠야 전체 화면 옵션이 확실히 먹는다
        prof = Path.home() / ".jarvis" / "hud-chrome"
        prof.mkdir(parents=True, exist_ok=True)
        cmd = ["open", "-na", chrome, "--args", f"--user-data-dir={prof}", f"--app={url}", "--start-fullscreen",
               "--no-first-run", "--no-default-browser-check", "--disable-session-crashed-bubble",
               "--autoplay-policy=no-user-gesture-required"]
    elif platform.system() == "Windows":
        cmd = ["cmd", "/c", "start", "", url]
    else:
        cmd = ["open", url]
    subprocess.run(cmd, capture_output=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    stop = threading.Event()
    worker = threading.Thread(
        target=run_pipeline, args=(asyncio.get_running_loop(), stop), name="pipeline", daemon=True
    )
    async with mcp.session_manager.run():  # /mcp (claude -p가 접속하는 도구 서버)
        worker.start()
        telegram.start(stop)  # 텔레그램 봇 (토큰이 있을 때)
        ticker = asyncio.create_task(widgets())
        hud = asyncio.create_task(_open_hud_if_needed())
        yield
        hud.cancel()
        ticker.cancel()
        stop.set()
        worker.join(timeout=2)


app = FastAPI(lifespan=lifespan)
app.add_middleware(Guard)  # /mcp 토큰, /ws 출처, Host 검사 (guard.py)


@app.get("/health")
def health() -> dict:
    return {"ok": True, **state}


@app.post("/api/voice")
async def api_voice(request: Request) -> dict:
    """휴대폰 웹앱: 녹음(audio/*) 또는 글(JSON {"text"}) → 답 + 자비스 목소리."""
    from . import remote
    ctype = request.headers.get("content-type", "")
    if ctype.startswith("application/json"):
        body = await request.json()
        if "client_log" in body:  # 휴대폰 화면이 보낸 오류 기록
            log.warning("phone client: %s", str(body["client_log"])[:500])
            return {"ok": True}
        return await asyncio.to_thread(remote.handle, text=str(body.get("text", "")), voice=bool(body.get("voice", True)))
    data = await request.body()
    return await asyncio.to_thread(remote.handle, audio=data, mime=ctype)


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    clients.add(ws)
    await ws.send_text(json.dumps({"type": "hello", "boot": BOOT_ID}))  # 새로 배포됐으면 화면이 스스로 새로고침
    await ws.send_text(json.dumps({"type": "status", "status": state["status"], "ts": time.time()}))
    for event in list(latest.values()):
        await ws.send_text(json.dumps(event, ensure_ascii=False))
    try:
        while True:
            msg = json.loads(await ws.receive_text())
            if msg.get("type") == "location":  # 화면이 위치 권한으로 얻은 현재 좌표
                from . import location
                try:
                    lat, lon = float(msg["lat"]), float(msg["lon"])
                    if -90 <= lat <= 90 and -180 <= lon <= 180:
                        await asyncio.to_thread(location.update, lat, lon, msg.get("accuracy"))
                except (KeyError, TypeError, ValueError):
                    pass
    except WebSocketDisconnect:
        clients.discard(ws)


# 맨 마지막에 붙여야 위의 /health, /ws 경로가 우선한다
app.mount("/", mcp.streamable_http_app(streamable_http_path="/mcp"))
