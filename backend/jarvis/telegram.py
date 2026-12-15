"""텔레그램 봇: 밖에서 자비스에게 글·음성으로 시키고, 자비스가 알림을 보내는 통로.

- 토큰은 .env 의 TELEGRAM_BOT_TOKEN (절대 로그·화면에 찍지 않는다).
- 주인만 쓴다: 처음 한 번, 자비스 화면·로그에 뜬 6자리 연결 코드를 봇에게 보내면 그 계정이 주인으로 저장된다.
  다른 사람의 메시지는 무시하고 보안 기록에 남긴다.
- 글: 바로 처리 명령(fastpath) → 아니면 Claude 로. 음성 메시지: 받아쓰기 후 같은 흐름.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

import httpx

from .config import DATA_DIR

log = logging.getLogger("jarvis.telegram")

STATE = DATA_DIR / "telegram.json"
SESSION_IDLE_S = 600  # 10분 안에 이어서 보내면 같은 대화로 이어감

transcribe: Callable[[object], str] | None = None  # server 가 받아쓰기 함수를 넣어 준다 (오디오 numpy → 글)
on_pair_code: Callable[[str], None] | None = None   # 연결 코드를 화면에 보여 줄 함수

_lock = threading.Lock()
_pair_code = ""


def _token() -> str:
    return os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()


def _load() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def _save(d: dict) -> None:
    STATE.write_text(json.dumps(d, ensure_ascii=False, indent=1))
    os.chmod(STATE, 0o600)


def owner_id() -> int | None:
    v = os.environ.get("TELEGRAM_OWNER_ID") or _load().get("owner_id")
    try:
        return int(v) if v else None
    except ValueError:
        return None


def enabled() -> bool:
    return bool(_token())


def _api(method: str, http_timeout: float = 15, **params) -> dict:
    r = httpx.post(f"https://api.telegram.org/bot{_token()}/{method}", json=params, timeout=http_timeout)
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"telegram {method}: {data.get('description', r.status_code)}")
    return data["result"]


def send(text: str, chat_id: int | None = None) -> bool:
    """주인에게 글 보내기 (연결 전이거나 실패하면 False). 알림 통로로 쓰인다."""
    chat = chat_id or owner_id()
    if not enabled() or not chat or not text:
        return False
    try:
        for i in range(0, len(text), 3900):  # 한 메시지 4096자 제한
            _api("sendMessage", chat_id=chat, text=text[i:i + 3900])
        return True
    except Exception as e:
        log.warning("send failed: %s", str(e)[:200])
        return False


def send_file(path: str | Path, caption: str = "", photo: bool = False) -> bool:
    """주인에게 파일이나 그림 보내기 (50MB 까지)."""
    chat, p = owner_id(), Path(path)
    if not enabled() or not chat or not p.is_file() or p.stat().st_size > 49_000_000:
        return False
    kind = "photo" if photo else "document"
    try:
        with p.open("rb") as f:
            r = httpx.post(f"https://api.telegram.org/bot{_token()}/send{kind.capitalize()}", data={"chat_id": chat, "caption": caption[:1000]},
                           files={kind: (p.name, f)}, timeout=120)
        return bool(r.json().get("ok"))
    except Exception as e:
        log.warning("send file failed: %s", type(e).__name__)  # 오류 글에 주소(토큰)가 들어갈 수 있어 종류만
        return False


def notify(text: str) -> None:
    """자비스의 자동 알림 (앞에 표시를 붙여 구분)."""
    send("🔔 " + text)


def status() -> dict:
    return {"enabled": enabled(), "paired": bool(owner_id()), "pair_code_pending": bool(_pair_code)}


# ── 메시지 처리 ─────────────────────────────────────────────────
def _download_voice(file_id: str) -> Path:
    f = _api("getFile", file_id=file_id)
    r = httpx.get(f"https://api.telegram.org/file/bot{_token()}/{f['file_path']}", timeout=60)
    r.raise_for_status()
    tmp = Path(tempfile.mkstemp(suffix=".ogg", prefix="jarvis-tg-")[1])
    tmp.write_bytes(r.content)
    return tmp


def _voice_to_text(file_id: str) -> str:
    if transcribe is None:
        raise RuntimeError("받아쓰기 준비 안 됨")
    path = _download_voice(file_id)
    try:
        from faster_whisper import decode_audio  # PyAV 로 ogg/opus 해독 (ffmpeg 불필요)
        audio = decode_audio(str(path), sampling_rate=16000)
        return transcribe(audio)
    finally:
        path.unlink(missing_ok=True)


def _answer(text: str) -> str:
    """fastpath → Claude. 한도·오류도 사람 말로 돌려준다."""
    from . import claude_cli, events, fastpath, usage
    events.next_turn()  # 확인이 필요한 작업은 "다음 메시지"의 응/아니에서만 실행
    quick = fastpath.handle(text)
    if quick:
        return quick
    d = _load()
    sid = d.get("session") if time.time() - d.get("session_ts", 0) < SESSION_IDLE_S else None
    question = ("[텔레그램 메시지: 주인이 밖에서 휴대폰으로 보냄. 답은 글로 읽힘. 주인은 자비스 화면 앞에 없을 수 있음]\n"
                + text)
    try:
        answer, sid = claude_cli.ask(question, session_id=sid, via="telegram", late=send)
    except claude_cli.ClaudeLimited as e:
        return fastpath.limited_reply(usage._when(e.until) if e.until else "잠시 뒤")
    except claude_cli.ClaudeError as e:
        return f"답변을 가져오지 못했어요: {str(e)[:200]}"
    d = _load()
    d.update(session=sid, session_ts=time.time())
    _save(d)
    return answer.strip() or "처리했어요."


def _try_pair(msg: dict) -> bool:
    global _pair_code
    text = (msg.get("text") or "").strip().replace(" ", "")
    if not _pair_code or _pair_code not in text:
        return False
    d = _load()
    d["owner_id"] = msg["from"]["id"]
    _save(d)
    _pair_code = ""
    send("자비스와 연결됐어요. 이제 여기서 글이나 음성 메시지로 시키시면 돼요.", msg["chat"]["id"])
    if on_pair_code:
        on_pair_code("")
    log.info("telegram paired")
    return True


def _handle(msg: dict) -> None:
    chat = msg["chat"]["id"]
    uid = msg.get("from", {}).get("id")
    owner = owner_id()
    if not owner:
        if not _try_pair(msg):
            send("자비스 화면에 나온 6자리 연결 코드를 보내 주세요.", chat)
        return
    if uid != owner or msg["chat"].get("type") != "private":
        from . import guard
        guard.record("telegram", "medium", "텔레그램: 주인이 아닌 계정의 메시지 차단",
                     {"user_id": uid, "username": msg.get("from", {}).get("username", "")}, dedupe_s=3600)
        return
    try:
        _api("sendChatAction", chat_id=chat, action="typing")
    except Exception:
        pass
    if msg.get("voice") or msg.get("audio"):
        try:
            text = _voice_to_text((msg.get("voice") or msg["audio"])["file_id"])
        except Exception as e:
            send(f"음성을 받아쓰지 못했어요: {str(e)[:150]}", chat)
            return
        if not text.strip():
            send("음성에서 말을 알아듣지 못했어요.", chat)
            return
        send(f"🎙 \"{text}\"", chat)
    else:
        text = (msg.get("text") or "").strip()
        if not text:
            return
        if text in ("/start", "/help"):
            send("자비스예요. 글이나 음성 메시지로 시키시면 돼요. 예: \"오늘 일정 알려줘\", \"집에 별일 없어?\"", chat)
            return
    log.info("telegram heard: %r", text[:200])
    with _lock:  # 한 번에 하나씩
        reply = _answer(text)
    send(reply, chat)


def _loop(stop: threading.Event) -> None:
    offset = _load().get("offset", 0)
    backoff = 5
    while not stop.is_set():
        try:
            updates = _api("getUpdates", http_timeout=40, offset=offset, allowed_updates=["message"], timeout=30)
            backoff = 5
        except Exception as e:
            log.warning("poll failed: %s", str(e)[:200])
            stop.wait(backoff)
            backoff = min(backoff * 2, 300)
            continue
        for u in updates:
            offset = u["update_id"] + 1
            d = _load()
            d["offset"] = offset
            _save(d)
            msg = u.get("message")
            if msg:
                threading.Thread(target=_safe_handle, args=(msg,), daemon=True).start()


def _safe_handle(msg: dict) -> None:
    try:
        _handle(msg)
    except Exception:
        log.exception("telegram handle failed")


def start(stop: threading.Event) -> None:
    """봇 시작. 주인이 아직 없으면 연결 코드를 만들어 화면·로그에 보여 준다."""
    global _pair_code
    if not enabled():
        log.info("telegram off (TELEGRAM_BOT_TOKEN 없음)")
        return
    if not owner_id():
        _pair_code = f"{secrets.randbelow(1_000_000):06d}"
        log.warning("telegram 연결 코드: %s (봇에게 이 숫자를 보내세요)", _pair_code)
        if on_pair_code:
            on_pair_code(_pair_code)
    threading.Thread(target=_loop, args=(stop,), daemon=True, name="telegram").start()
    log.info("telegram bot polling")


def pair_code() -> str:
    return _pair_code
