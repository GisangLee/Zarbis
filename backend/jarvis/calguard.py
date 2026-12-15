"""일정 충돌 경고: 시간이 겹치는 일정, 이동 시간 때문에 갈 수 없는 일정을 미리 찾는다.

- 앞으로 7일치 캘린더(시간 지정 일정만, 거절한 일정·'바쁨 아님' 일정 제외)를 본다.
- 겹침: 앞 일정이 끝나기 전에 다음 일정이 시작.
- 이동: 같은 날 이어지는 두 일정에 서로 다른 장소가 있으면 ODsay 대중교통 시간을 계산해
  (사이 시간 < 이동 시간) → 불가능, (사이 시간 < 이동 시간 + 15분) → 빠듯.
- 서버가 30분마다(일정이 바뀌면 바로) 확인하고, 새로 생긴 문제만 한 번 알린다.
결과·캐시: data/calguard.json
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta

from .config import DATA_DIR

log = logging.getLogger("jarvis.calguard")
STATE = DATA_DIR / "calguard.json"
SLACK_MIN = 15  # 이동 시간 외 여유
ONLINE = re.compile(r"https?://|zoom|meet\.google|teams|webex|온라인|화상|비대면|전화", re.I)
_lock = threading.Lock()


def _load() -> dict:
    try:
        d = json.loads(STATE.read_text())
    except Exception:
        d = {}
    d.setdefault("travel", {})   # "A|B" → {"min": 52, "ts": ...}
    d.setdefault("alerted", {})  # 문제 키 → 알린 시각
    d.setdefault("last", 0)
    return d


def _save(d: dict) -> None:
    STATE.write_text(json.dumps(d, ensure_ascii=False, indent=1))
    STATE.chmod(0o600)


def _events(days: int) -> list[dict]:
    from .tools import google
    if google.load_credentials() is None:
        return []
    start = datetime.now().astimezone()
    items = google._service("calendar", "v3").events().list(
        calendarId="primary", timeMin=start.isoformat(), timeMax=(start + timedelta(days=days)).isoformat(),
        singleEvents=True, orderBy="startTime", maxResults=200).execute().get("items", [])
    out = []
    for e in items:
        if "dateTime" not in e.get("start", {}) or e.get("transparency") == "transparent":
            continue
        me = next((a for a in e.get("attendees", []) if a.get("self")), None)
        if me and me.get("responseStatus") == "declined":
            continue
        out.append({"id": e["id"], "title": e.get("summary", "(제목 없음)"),
                    "start": datetime.fromisoformat(e["start"]["dateTime"]),
                    "end": datetime.fromisoformat(e["end"]["dateTime"]),
                    "location": (e.get("location") or "").strip()})
    return out


def _place_key(loc: str) -> str:
    return re.sub(r"\s+", " ", loc).strip().lower()


def _travel_min(a: str, b: str, d: dict) -> int | None:
    """두 장소 사이 대중교통 시간(분). 찾지 못하면 None. 하루 동안 캐시."""
    key = f"{_place_key(a)}|{_place_key(b)}"
    c = d["travel"].get(key)
    if c and time.time() - c["ts"] < 86400:
        return c["min"]
    from .tools import korea
    try:
        pa = korea._commute_place(a) or korea._kakao_place(a)
        pb = korea._commute_place(b) or korea._kakao_place(b)
        if not pa or not pb:
            m = None
        else:
            paths = korea._odsay_routes(pa, pb)
            m = min(p["info"]["totalTime"] for p in paths) if paths else None
    except Exception as e:
        log.warning("travel time %s → %s failed: %s", a, b, e)
        m = None
    d["travel"][key] = {"min": m, "ts": time.time()}
    return m


def _hm(dt: datetime) -> str:
    wd = "월화수목금토일"[dt.weekday()]
    return f"{dt.month}/{dt.day}({wd}) {dt.strftime('%H:%M')}"


def _say_time(dt: datetime) -> str:
    today = datetime.now().date()
    day = {0: "오늘", 1: "내일", 2: "모레"}.get((dt.date() - today).days, f"{dt.month}월 {dt.day}일")
    h = dt.hour
    ampm = "오전" if h < 12 else "오후"
    h12 = h % 12 or 12
    return f"{day} {ampm} {h12}시" + (f" {dt.minute}분" if dt.minute else "")


def find(days: int = 7) -> list[dict]:
    """겹침·이동 불가·빠듯함 목록."""
    with _lock:
        d = _load()
        evs = _events(days)
        out = []
        for i, a in enumerate(evs):
            for b in evs[i + 1:]:
                if b["start"] >= a["end"]:
                    break
                out.append({"kind": "겹침", "a": a, "b": b,
                            "say": f"{_say_time(b['start'])} '{b['title']}' 일정이 '{a['title']}' 일정과 시간이 겹쳐요."})
        for a, b in zip(evs, evs[1:]):
            if b["start"] < a["end"] or a["start"].date() != b["start"].date():
                continue
            if not a["location"] or not b["location"] or _place_key(a["location"]) == _place_key(b["location"]):
                continue
            if ONLINE.search(a["location"]) or ONLINE.search(b["location"]):
                continue
            gap = int((b["start"] - a["end"]).total_seconds() // 60)
            if gap > 240:
                continue
            need = _travel_min(a["location"], b["location"], d)
            if need is None:
                continue
            if gap < need:
                kind, tail = "이동 불가", f"대중교통으로 {need}분 걸리는데 사이 시간이 {gap}분뿐이에요."
            elif gap < need + SLACK_MIN:
                kind, tail = "빠듯함", f"대중교통으로 {need}분 걸려서 사이 {gap}분이면 빠듯해요."
            else:
                continue
            out.append({"kind": kind, "a": a, "b": b, "travel_min": need, "gap_min": gap,
                        "say": f"{_say_time(a['end'])} '{a['title']}' 끝나고 {b['location']}의 '{b['title']}'까지 {tail}"})
        d["last"] = time.time()
        _save(d)
    return out


def _key(c: dict) -> str:
    return f"{c['kind']}|{c['a']['id']}|{c['b']['id']}|{c['a']['end'].isoformat()}|{c['b']['start'].isoformat()}"


def _public(c: dict) -> dict:
    r = {"kind": c["kind"], "message": c["say"],
         "first": {"title": c["a"]["title"], "time": f"{_hm(c['a']['start'])}~{c['a']['end'].strftime('%H:%M')}",
                   "location": c["a"]["location"]},
         "second": {"title": c["b"]["title"], "time": f"{_hm(c['b']['start'])}~{c['b']['end'].strftime('%H:%M')}",
                    "location": c["b"]["location"]}}
    if "travel_min" in c:
        r.update(travel_min=c["travel_min"], gap_min=c["gap_min"])
    return r


def tick() -> None:
    """서버 루프: 새로 생긴 문제만 알린다 (같은 문제는 다시 알리지 않음)."""
    try:
        found = find(7)
    except Exception:
        log.exception("calendar conflict check failed")
        return
    d = _load()
    now = time.time()
    d["alerted"] = {k: t for k, t in d["alerted"].items() if now - t < 8 * 86400}
    new = [c for c in found if _key(c) not in d["alerted"]]
    if not new:
        _save(d)
        return
    for c in new:
        d["alerted"][_key(c)] = now
    _save(d)
    from . import notify
    text = " ".join(c["say"] for c in new[:3]) + (f" 그 밖에 {len(new) - 3}건 더 있어요." if len(new) > 3 else "")
    notify.deliver("📅 일정 충돌", text, background=True)
    log.info("calendar conflicts alerted: %d", len(new))


def evening_line() -> str:
    """저녁 정리에 넣을 내일 문제 한 줄."""
    tomorrow = (datetime.now() + timedelta(days=1)).date()
    try:
        cs = [c for c in find(2) if c["b"]["start"].date() == tomorrow]
    except Exception:
        return ""
    return " ".join(c["say"] for c in cs[:2])


def register_tools() -> None:
    from .tools import mcp

    @mcp.tool()
    def calendar_conflicts(days: int = 7) -> list[dict] | str:
        """Find calendar problems in the next N days: overlapping events, and back-to-back events in different
        places where public-transit travel time does not fit the gap ('이동 불가') or is tight ('빠듯함').
        Use for "일정 겹치는 거 있어?", "이번 주 일정 괜찮아?"."""
        cs = find(max(1, min(days, 31)))
        return [_public(c) for c in cs] or "겹치거나 이동이 빠듯한 일정이 없어요."
