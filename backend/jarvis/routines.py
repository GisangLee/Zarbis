"""하루 루틴: 기상 시각 아침 브리핑, 취침 30분 전 저녁 정리, "잘게" 취침 모드, 비 소식 알림.

모두 정해진 틀로 만든다 (Claude 를 쓰지 않음 → 사용 한도와 무관하게 항상 동작).
집에 있으면 Mac 으로 말하고, 외출 중이면 텔레그램으로 보낸다.
"""

from __future__ import annotations

import json
import logging
import subprocess
import threading
import time
from datetime import datetime, timedelta

from .config import DATA_DIR

log = logging.getLogger("jarvis.routines")

STATE = DATA_DIR / "routine.json"
DEFAULTS = {
    "wake": "07:20",      # 아침 브리핑 시각 = 평소 기상 시각
    "sleep": "00:00",     # 평소 취침 시각
    "evening_before_min": 30,
    "morning": True,
    "evening": True,
    "rain_alert": True,
    "_morning_done": "",
    "_evening_done": "",
    "_rain_done": "",
}


def load() -> dict:
    try:
        d = json.loads(STATE.read_text())
    except (OSError, ValueError):
        d = {}
    return {**DEFAULTS, **d}


def save(d: dict) -> None:
    STATE.write_text(json.dumps(d, ensure_ascii=False, indent=1))


def _hm(s: str) -> tuple[int, int]:
    h, m = (int(x) for x in s.split(":"))
    return h % 24, m


def _hm_say(h: int, m: int) -> str:
    ap = "오전" if h < 12 else "오후"
    hh = h % 12 or 12
    return f"{ap} {hh}시" + (f" {m}분" if m else "")


def evening_time(d: dict | None = None) -> tuple[int, int]:
    d = d or load()
    h, m = _hm(d["sleep"])
    t = datetime(2000, 1, 2, h, m) - timedelta(minutes=int(d["evening_before_min"]))
    return t.hour, t.minute


# ── 문장 만들기 ─────────────────────────────────────────────────
def _weather(day: int) -> tuple[str, int]:
    """(문장, 비 올 확률 최대값)."""
    from .tools import korea
    r = korea.weather("", 2)
    if isinstance(r, str):
        return "", 0
    if day == 0:
        n, d = r["now"], r["daily"][0]
        rain = max([h.get("rain_chance", 0) for h in r.get("next_12h", [])] + [d.get("rain_chance", 0)])
        s = f"지금 바깥은 {round(n['temp'])}도, {n['sky']}이고, 오늘 최고 {round(d['max'])}도, 최저 {round(d['min'])}도예요."
        fd = (r.get("fine_dust") or {}).get("pm10_grade")
        if fd:
            s += f" 미세먼지는 {fd}이에요."
    else:
        d = r["daily"][1]
        rain = d.get("rain_chance", 0)
        s = f"내일은 {d['sky']}, 최고 {round(d['max'])}도, 최저 {round(d['min'])}도예요."
    if rain >= 50:
        s += f" 비 올 확률이 {rain}%라 우산을 챙기세요."
    return s, rain


def _events_on(day: int) -> list[dict]:
    from .tools import google
    if google.load_credentials() is None:
        return []
    start = (datetime.now() + timedelta(days=day)).replace(hour=0, minute=0, second=0, microsecond=0).astimezone()
    items = google._service("calendar", "v3").events().list(
        calendarId="primary", timeMin=start.isoformat(), timeMax=(start + timedelta(days=1)).isoformat(),
        singleEvents=True, orderBy="startTime", maxResults=20).execute().get("items", [])
    return [google._event_item(e) for e in items]


def _event_say(e: dict) -> str:
    if e["all_day"]:
        return f"종일 일정 '{e['title']}'"
    t = datetime.fromisoformat(e["start"])
    return f"{_hm_say(t.hour, t.minute)} '{e['title']}'"


def _open_tasks() -> list[dict]:
    from .tools import google
    if google.load_credentials() is None:
        return []
    r = google.tasks_list()
    return r if isinstance(r, list) else []


def _unread() -> int:
    from .tools import google
    if google.load_credentials() is None:
        return 0
    return google._service("gmail", "v1").users().messages().list(
        userId="me", q="is:unread in:inbox newer_than:1d", maxResults=50).execute().get("resultSizeEstimate", 0)


def _safe(fn, default):
    try:
        return fn()
    except Exception as e:
        log.info("routine part skipped (%s): %s", getattr(fn, "__name__", "?"), str(e)[:150])
        return default


def morning_text() -> str:
    s = ["좋은 아침이에요."]
    w, _ = _safe(lambda: _weather(0), ("", 0))
    if w:
        s.append(w)
    evs = _safe(lambda: _events_on(0), [])
    if evs:
        s.append(f"오늘 일정은 {len(evs)}개예요. 첫 일정은 {_event_say(evs[0])}이에요.")
    else:
        s.append("오늘은 잡힌 일정이 없어요.")
    tasks = _safe(_open_tasks, [])
    if tasks:
        s.append(f"할 일이 {len(tasks)}개 남아 있고, 맨 위는 '{tasks[0].get('title', '')}'이에요.")
    from . import mailbrain
    line = _safe(mailbrain.morning_line, "")
    if line:
        s.append(line)
    else:
        n = _safe(_unread, 0)
        if n:
            s.append(f"어제부터 온 안 읽은 메일이 {n}통 있어요.")
    from . import market
    line = _safe(market.morning_line, "")
    if line:
        s.append(line)
    from . import study
    line = _safe(study.morning_line, "")
    if line:
        s.append(line)
    from . import selfcheck
    line = _safe(selfcheck.morning_line, "")
    if line:
        s.append(line)
    return " ".join(s)


def evening_text() -> str:
    s = ["오늘 하루 수고 많으셨어요."]
    evs = _safe(lambda: _events_on(1), [])
    if evs:
        s.append(f"내일 일정은 {len(evs)}개이고, 첫 일정은 {_event_say(evs[0])}이에요.")
    else:
        s.append("내일은 잡힌 일정이 없어요.")
    tasks = _safe(_open_tasks, [])
    if tasks:
        s.append(f"남은 할 일은 {len(tasks)}개예요.")
    from . import calguard
    line = _safe(calguard.evening_line, "")
    if line:
        s.append(line)
    w, _ = _safe(lambda: _weather(1), ("", 0))
    if w:
        s.append(w)
    d = load()
    h, m = _hm(d["wake"])
    s.append(f"내일 아침 {_hm_say(h, m)}에 브리핑해 드릴게요.")
    return " ".join(s)


# ── 실행 ────────────────────────────────────────────────────────
def _deliver(title: str, text: str, prefer_voice: bool = True) -> str:
    from . import notify
    return notify.deliver(title, text, voice=prefer_voice)


def _push(text: str) -> bool:
    from . import notify
    return bool(notify.push and notify.push(text))


def _today() -> str:
    return time.strftime("%Y-%m-%d")


def morning_due(d: dict | None = None) -> bool:
    d = d or load()
    if not d["morning"] or d["_morning_done"] == _today():
        return False
    h, m = _hm(d["wake"])
    now = time.localtime()
    return (now.tm_hour, now.tm_min) >= (h, m) and now.tm_hour < max(12, h + 3)  # 늦게 켜져도 오전 중엔 함


def evening_due(d: dict | None = None) -> bool:
    d = d or load()
    if not d["evening"]:
        return False
    eh, em = evening_time(d)
    now = datetime.now()
    target = now.replace(hour=eh, minute=em, second=0, microsecond=0)
    if target > now + timedelta(hours=12):  # 예: 23:30 목표인데 지금이 0:10 → 어제 23:30 분
        target -= timedelta(days=1)
    key = target.strftime("%Y-%m-%d")
    return d["_evening_done"] != key and target <= now < target + timedelta(hours=1)


def run_morning(extra: str = "") -> str:
    d = load()
    d["_morning_done"] = _today()
    save(d)
    text = morning_text() + (" " + extra if extra else "")
    how = _deliver("☀️ 아침 브리핑", text)
    log.info("morning briefing via %s", how)
    return text


def run_evening() -> str:
    d = load()
    eh, em = evening_time(d)
    now = datetime.now()
    target = now.replace(hour=eh, minute=em)
    if target > now + timedelta(hours=12):
        target -= timedelta(days=1)
    d["_evening_done"] = target.strftime("%Y-%m-%d")
    save(d)
    text = evening_text()
    how = _deliver("🌙 저녁 정리", text)
    log.info("evening wrap-up via %s", how)
    return text


def rain_alert_on_leave() -> None:
    """외출 감지 때: 앞으로 12시간 안에 비 소식이 있으면 텔레그램으로 (하루 한 번)."""
    d = load()
    if not d["rain_alert"] or d["_rain_done"] == _today():
        return
    w, rain = _safe(lambda: _weather(0), ("", 0))
    if rain >= 50:
        if _push(f"☔ 오늘 비 올 확률이 {rain}%예요. 우산 챙기셨어요?"):
            d["_rain_done"] = _today()
            save(d)


def sleep_mode() -> str:
    """"잘게": 음악 멈춤 → 내일 요약 → (말이 끝나면) 화면 끄기."""
    try:
        from .tools import spotify
        spotify.spotify_control("pause")
    except Exception:
        pass
    parts = ["편히 주무세요."]
    evs = _safe(lambda: _events_on(1), [])
    if evs:
        parts.insert(0, f"내일 첫 일정은 {_event_say(evs[0])}이에요.")
    d = load()
    h, m = _hm(d["wake"])
    parts.insert(len(parts) - 1, f"내일 {_hm_say(h, m)}에 깨워 드릴게요." if d["morning"] else "")
    text = " ".join(p for p in parts if p)
    delay = 3 + len(text) * 0.12  # 말이 끝날 즈음

    def _off() -> None:
        time.sleep(delay)
        subprocess.run(["/usr/bin/pmset", "displaysleepnow"], capture_output=True)
    threading.Thread(target=_off, daemon=True).start()
    return text


# ── 음성으로 바꾸기 (MCP 도구) ──────────────────────────────────
def settings_text() -> dict:
    d = load()
    eh, em = evening_time(d)
    return {"wake": d["wake"], "sleep": d["sleep"],
            "morning_briefing": d["wake"] if d["morning"] else "off",
            "evening_wrapup": f"{eh:02d}:{em:02d}" if d["evening"] else "off",
            "rain_alert_on_leave": d["rain_alert"]}


def register_tools() -> None:
    from .tools import mcp

    @mcp.tool()
    def daily_routine(wake: str = "", sleep: str = "", morning: bool | None = None, evening: bool | None = None,
                      rain_alert: bool | None = None, run_now: str = "") -> dict:
        """Daily routine settings: morning briefing at wake time (weather, today's events, tasks, unread mail,
        security), evening wrap-up 30 min before sleep (tomorrow's events/weather), rain alert on leaving.
        wake/sleep 'HH:MM' ("기상 시간 7시로 바꿔", "12시에 자"). morning/evening/rain_alert to turn on/off.
        run_now 'morning' or 'evening' to deliver one now ("아침 브리핑 지금 해줘"). Call with no args to show."""
        d = load()
        for k, v in (("wake", wake), ("sleep", sleep)):
            if v:
                try:
                    h, m = _hm(v)
                except ValueError:
                    return {"error": f"{k} 는 'HH:MM' 형식으로"}
                d[k] = f"{h:02d}:{m:02d}"
        for k, v in (("morning", morning), ("evening", evening), ("rain_alert", rain_alert)):
            if v is not None:
                d[k] = bool(v)
        save(d)
        if wake:
            from .tools import report
            report.BRIEF_FILE.write_text(d["wake"])  # 보안 보고도 기상 시각에 함께
        out = settings_text()
        if run_now == "morning":
            out["spoken"] = morning_text()
        elif run_now == "evening":
            out["spoken"] = evening_text()
        return out
