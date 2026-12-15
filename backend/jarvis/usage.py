"""Claude 사용 한도 관리.

claude -p 는 응답마다 rate_limit_event 로 5시간·7일 한도의 사용률(utilization)과 초기화 시각을 알려 준다.
이 값을 저장해 두고:
- 한도에 가까워지면 미리 알리고(80%, 95%), 자동으로 가벼운 모델(Haiku)로 바꿔 아낀다.
- 한도에 걸리면 초기화 시각까지 Claude를 부르지 않는다(헛걸음 방지). 대체 API 키가 있으면 그걸로 답한다.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timedelta
from typing import Callable

from .config import DATA_DIR

log = logging.getLogger("jarvis.usage")
STATE = DATA_DIR / "claude_usage.json"
CALLS = DATA_DIR / "claude_calls.jsonl"
_lock = threading.Lock()

WARN_AT = (0.8, 0.95)          # 이 사용률을 넘으면 한 번씩 알림
SAVE_AT = 0.7                  # 5시간 한도가 이만큼 차면 가벼운 모델로
LIGHT_MODEL = "haiku"

# 알림을 받을 곳 (server 가 화면·텔레그램을 연결한다): fn(text)
notify_hooks: list[Callable[[str], None]] = []


def _load() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def _save(d: dict) -> None:
    STATE.write_text(json.dumps(d, ensure_ascii=False))


def _notify(text: str) -> None:
    log.warning("usage: %s", text)
    for fn in list(notify_hooks):
        try:
            fn(text)
        except Exception:
            log.exception("usage notify failed")


def _when(ts: float) -> str:
    """초기화 시각을 말하기 좋게: '오후 11시 50분', 내일이면 '내일 오전 3시'."""
    t = datetime.fromtimestamp(ts)
    now = datetime.now()
    day = "" if t.date() == now.date() else ("내일 " if t.date() == (now + timedelta(days=1)).date()
                                             else f"{t.month}월 {t.day}일 ")
    ap = "오전" if t.hour < 12 else "오후"
    h = t.hour % 12 or 12
    return f"{day}{ap} {h}시" + (f" {t.minute}분" if t.minute else "")


def update(info: dict) -> None:
    """rate_limit_event.rate_limit_info 를 반영한다."""
    wins = info.get("unifiedWindows") or {}
    with _lock:
        d = _load()
        warned = d.get("warned", {})
        for name in ("five_hour", "seven_day"):
            w = wins.get(name)
            if not w:
                continue
            util = float(w.get("utilization") or 0)
            reset = float(w.get("resetsAt") or 0)
            prev = d.get(name, {})
            if prev.get("resetsAt") != reset:  # 새 창이 시작됐으면 알림 기록 초기화
                warned[name] = 0
            d[name] = {"utilization": util, "resetsAt": reset, "status": w.get("status", "")}
            for lvl in WARN_AT:
                if util >= lvl and warned.get(name, 0) < lvl:
                    warned[name] = lvl
                    label = "5시간" if name == "five_hour" else "이번 주(7일)"
                    _notify(f"Claude {label} 사용량이 {round(util * 100)}%예요. {_when(reset)}에 초기화돼요."
                            + (" 지금부터는 가벼운 모델로 아껴 쓸게요." if name == "five_hour" and util >= SAVE_AT else ""))
        d["warned"] = warned
        if info.get("status") and info["status"] != "allowed":
            d["limited_until"] = float(info.get("resetsAt") or 0) or time.time() + 3600
        elif d.get("limited_until") and time.time() >= d["limited_until"]:
            d["limited_until"] = 0
        d["updated"] = time.time()
        _save(d)


def record_call(result: dict, model: str, via: str) -> None:
    """한 번의 claude 호출 기록 (비용·토큰)."""
    u = result.get("usage") or {}
    row = {"ts": time.time(), "model": model, "via": via, "cost_usd": result.get("total_cost_usd"),
           "in": (u.get("input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0),
           "cached": u.get("cache_read_input_tokens") or 0, "out": u.get("output_tokens") or 0}
    with _lock, CALLS.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def mark_limited(err: str) -> float:
    """'resets 11:50pm' 같은 오류 문구에서 초기화 시각을 읽어 한도 상태로 표시한다."""
    until = 0.0
    m = re.search(r"resets\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)", err.lower())
    if m:
        h, mi = int(m.group(1)) % 12, int(m.group(2) or 0)
        if m.group(3) == "pm":
            h += 12
        t = datetime.now().replace(hour=h, minute=mi, second=0, microsecond=0)
        if t <= datetime.now():
            t += timedelta(days=1)
        until = t.timestamp()
    with _lock:
        d = _load()
        until = until or d.get("five_hour", {}).get("resetsAt") or time.time() + 3600
        first = not d.get("limited_until") or d["limited_until"] < time.time()
        d["limited_until"] = until
        _save(d)
    if first:
        _notify(f"Claude 사용 한도에 걸렸어요. {_when(until)}에 풀려요. 그동안 간단한 명령과 자동 알림은 계속 돼요.")
    return until


def limited_until() -> float:
    d = _load()
    u = float(d.get("limited_until") or 0)
    if u and time.time() >= u:
        with _lock:
            d = _load()
            d["limited_until"] = 0
            _save(d)
        _notify("Claude 사용 한도가 풀렸어요. 다시 모든 질문에 답할 수 있어요.")
        return 0
    return u


def fallback_key() -> str:
    """한도에 걸렸을 때 쓸 Anthropic API 키 (backend/.env 의 JARVIS_FALLBACK_API_KEY). 없으면 빈 문자열."""
    return os.environ.get("JARVIS_FALLBACK_API_KEY", "").strip()


def choose_model(default: str) -> str:
    """5시간 한도가 SAVE_AT 이상 찼으면 가벼운 모델로."""
    d = _load()
    fh = d.get("five_hour", {})
    if fh and float(fh.get("utilization") or 0) >= SAVE_AT and time.time() < float(fh.get("resetsAt") or 0):
        return LIGHT_MODEL
    return default


def summary() -> dict:
    d = _load()
    out = {}
    for name, label in (("five_hour", "5시간 한도"), ("seven_day", "7일 한도")):
        w = d.get(name)
        if w:
            out[label] = {"used_percent": round(w["utilization"] * 100), "resets": _when(w["resetsAt"])}
    lu = limited_until()
    out["limited"] = bool(lu)
    if lu:
        out["limited_until"] = _when(lu)
    out["fallback_api_key"] = bool(fallback_key())
    # 오늘 호출 수·비용(참고용, 구독제에서는 실제 청구액이 아님)
    today = datetime.now().replace(hour=0, minute=0, second=0).timestamp()
    n, cost = 0, 0.0
    if CALLS.exists():
        for line in CALLS.read_text().splitlines()[-2000:]:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r["ts"] >= today:
                n += 1
                cost += r.get("cost_usd") or 0
    out["today_calls"] = n
    out["today_cost_usd_equivalent"] = round(cost, 3)
    return out


def speech() -> str:
    """사용량을 한두 문장으로."""
    s = summary()
    parts = []
    if s.get("limited"):
        parts.append(f"지금은 Claude 사용 한도에 걸려 있어요. {s['limited_until']}에 풀려요.")
    for label in ("5시간 한도", "7일 한도"):
        if label in s:
            parts.append(f"{label}는 {s[label]['used_percent']}% 썼고 {s[label]['resets']}에 초기화돼요.")
    if not parts:
        return "아직 사용량 정보가 없어요. 한 번 대화하고 나면 알 수 있어요."
    parts.append(f"오늘 Claude에게 {s['today_calls']}번 물어봤어요.")
    return " ".join(parts)
