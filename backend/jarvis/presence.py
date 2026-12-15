"""귀가 감지와 외출 모드.

내 휴대폰이 집 와이파이에 있는지로 집에 있는지 판단한다.
- 수집기(netcollect.sh)가 휴대폰 IP에 핑을 보내 ARP 항목을 새로 고치고 `arp -anx`를 남긴다.
  휴대폰은 화면이 꺼져 있어도 와이파이 칩이 ARP에 대답하므로, 항목의 만료 시각이 살아 있으면 '집에 있음'.
- 마지막 응답 후 일정 시간(기본 1분)이 지나면 '외출'. 다시 보이면 바로 '귀가'.
- 귀가: 인사 + 브리핑(날씨, 오늘 남은 일정·할 일, 안 읽은 메일, 외출 중 보안 기록).
  외출 모드에서 자동으로 켠 관리자 감시 모드는 끈다.
- 외출: 음악 일시정지, 화면 잠금, (가능하면) 관리자 감시 모드 켜기, 보안 감시 주기 단축.
  외출 중 위험 경보·처음 보는 기기는 전화로 알린다 (30분에 한 번까지).
"""

import json
import logging
import re
import subprocess
import threading
import time

from . import events, guard
from .config import DATA_DIR

log = logging.getLogger("jarvis.presence")
FILE = DATA_DIR / "presence.json"
_lock = threading.Lock()
# 서버가 시작할 때 채운다: 귀가·외출 때 할 일 (말하기 등 서버 상태가 필요한 것)
hooks: dict = {"arrive": lambda: None, "leave": lambda: None}

DEFAULTS = {
    "phone_mac": "", "phone_ip": "", "state": "unknown", "last_seen": 0.0, "changed_at": 0.0,
    "away_after_min": 1, "greet": True, "lock_on_leave": True, "pause_music_on_leave": True,
    "deep_monitor_when_away": True, "call_on_alert_when_away": True,
    "_deep_auto": False, "_last_alert_call": 0.0, "_alerted": [],
}


def load() -> dict:
    d = dict(DEFAULTS)
    if FILE.exists():
        try:
            d.update(json.loads(FILE.read_text()))
        except ValueError:
            pass
    return d


def save(d: dict) -> None:
    FILE.write_text(json.dumps(d, ensure_ascii=False, indent=1))


def _snap_dir():
    from .tools import netguard
    return netguard.SNAP


def _arpx() -> dict[str, dict]:
    """MAC → {ip, fresh}. fresh = 만료되지 않은 ARP 항목 (지금 연결돼 있음)."""
    from .tools import netguard
    netguard._snapshot("arp.txt")  # 새로 받아 오기 (5초 이상 지났으면)
    try:
        out = (_snap_dir() / "arpx.txt").read_text(errors="replace")
    except OSError:
        return {}
    res: dict[str, dict] = {}
    for line in out.splitlines()[1:]:
        c = line.split()
        if len(c) < 4 or not re.fullmatch(r"\d+\.\d+\.\d+\.\d+", c[0]) or ":" not in c[1]:
            continue
        mac = netguard._norm_mac(c[1])
        # Expire(O)는 Mac이 보내기만 해도 다시 채워진다. 휴대폰이 실제로 응답했는지는 Expire(I)(받은 쪽)로 본다.
        exp = _expire_s(c[3])
        fresh = exp is not None
        if mac not in res or fresh:
            res[mac] = {"ip": c[0], "fresh": fresh, "expire": exp}
    return res


def _expire_s(v: str) -> int | None:
    """arp -anx 의 Expire 값("2m39s", "45s", "1h2m3s") → 초. 만료·없음이면 None."""
    if v in ("expired", "(none)") or not re.fullmatch(r"(\d+h)?(\d+m)?(\d+s)?", v) or not v:
        return None
    t = 0
    for num, unit in re.findall(r"(\d+)([hms])", v):
        t += int(num) * {"h": 3600, "m": 60, "s": 1}[unit]
    return t


def _set_probe(d: dict) -> None:
    """수집기에게 휴대폰 IP 핑과 2분마다 네트워크 훑기를 부탁한다."""
    from .tools import netguard
    snap = _snap_dir()
    if not d["phone_mac"]:
        (snap / "probe").unlink(missing_ok=True)
        (snap / "sweep").unlink(missing_ok=True)
        return
    if d["phone_ip"]:
        (snap / "probe").write_text(d["phone_ip"] + "\n")
    gw, itf = netguard._gateway()
    me, _ = netguard._my_net(itf)
    if me:
        (snap / "sweep").write_text(".".join(me.split(".")[:3]) + "\n")


# ── 상태 판단 (서버가 30초마다) ──────────────────────────────────
def tick() -> None:
    on_arrive, on_leave = hooks["arrive"], hooks["leave"]
    with _lock:
        d = load()
        if not d["phone_mac"]:
            return
        _set_probe(d)
        table = _arpx()
        now = time.time()
        if not table:
            # 공유기조차 안 보임 = 네트워크 정보를 못 받는 중(로컬 네트워크 권한 없음·와이파이 끊김).
            # 휴대폰이 안 보인다고 외출로 바꾸면 안 되므로 판단을 미루고, 그 시간만큼 기준을 늦춘다.
            if not d.get("_blind_since"):
                d["_blind_since"] = now
                save(d)
                log.warning("presence: 네트워크 정보 없음 → 귀가 감지 일시 중지")
            return
        if d.get("_blind_since"):
            d["last_seen"] = max(d["last_seen"], now)  # 못 보던 동안은 외출로 치지 않음
            d["_blind_since"] = 0
        hit = table.get(d["phone_mac"])
        if hit and hit["ip"] != d["phone_ip"]:
            d["phone_ip"] = hit["ip"]  # 공유기가 휴대폰 주소를 바꿨음
            _set_probe(d)
        # macOS는 휴대폰에게서 응답을 받을 때마다 ARP 항목의 받은 쪽 남은 시간(Expire(I))을 최댓값(약 2분 40초)으로 다시 채운다.
        # 떠난 휴대폰도 항목은 몇 분간 "살아 있음"으로 남으므로, 남은 시간이 얼마나 깎였는지로
        # "마지막으로 응답한 시각"을 계산한다. (안드로이드는 핑에는 답하지 않아도 ARP에는 답한다)
        seen = False
        if hit and hit["fresh"]:
            life = max(d.get("_arp_life", 0), hit["expire"] or 0, 120)
            d["_arp_life"] = life
            heard = now - (life - (hit["expire"] or 0))
            seen = now - heard <= 75
        prev = d["state"]
        if seen:
            d["last_seen"] = max(d["last_seen"], heard)
            if prev != "home":
                d.update(state="home", changed_at=now)
        elif prev == "home" and now - d["last_seen"] > d["away_after_min"] * 60:
            d.update(state="away", changed_at=now)
        elif prev == "unknown" and now - d.get("changed_at", 0) > d["away_after_min"] * 60:
            d.update(state="away", changed_at=now)  # 켜고 나서 계속 안 보이면 외출로 (인사 없이)
        if d["state"] == "unknown" and not d.get("changed_at"):
            d["changed_at"] = now
        save(d)
        state = d["state"]
    if state != prev:
        log.info("presence: %s -> %s", prev, state)
        events.emit("presence", state=state, since=time.strftime("%H:%M"))
        guard.record("presence", "info", "귀가" if state == "home" else "외출", {"from": prev}, dedupe_s=1)
        if state == "home" and prev == "away":
            # 휴대폰으로 감지된 귀가는 환영 전화 → (끝나면) 화면 브리핑. 말로 "다녀왔어"는 브리핑만.
            threading.Thread(target=hooks.get("arrive_detected") or on_arrive, daemon=True).start()
        elif state == "away" and prev == "home":
            threading.Thread(target=on_leave, daemon=True).start()
    if state == "away":
        _away_watch()


def set_manual(state: str) -> str:
    """말로 바꾸기: "나 나간다" / "다녀왔어"."""
    on_arrive, on_leave = hooks["arrive"], hooks["leave"]
    with _lock:
        d = load()
        prev = d["state"]
        now = time.time()
        d.update(state=state, changed_at=now)
        if state == "home":
            d["last_seen"] = now
        else:
            d["last_seen"] = now - d["away_after_min"] * 60 - 1  # 휴대폰이 아직 보여도 외출로 유지하지 않도록
        save(d)
    events.emit("presence", state=state, since=time.strftime("%H:%M"))
    guard.record("presence", "info", "귀가" if state == "home" else "외출", {"from": prev, "manual": True}, dedupe_s=1)
    if state == "home" and prev != "home":
        threading.Thread(target=on_arrive, daemon=True).start()
    elif state == "away" and prev != "away":
        threading.Thread(target=on_leave, daemon=True).start()
    return state


# ── 외출 ─────────────────────────────────────────────────────────
def leave_actions() -> list[str]:
    d = load()
    done = []
    if d["pause_music_on_leave"]:
        try:
            from .tools import spotify
            if (spotify.track_info() or {}).get("playing"):
                spotify.spotify_control("pause")
                done.append("음악 일시정지")
        except Exception:
            pass
    if d["deep_monitor_when_away"]:
        try:
            from .tools import deepwatch
            if not deepwatch.active() and deepwatch._bpf_ok():
                r = deepwatch.start_now()
                if "on" in r:
                    d["_deep_auto"] = True
                    done.append("관리자 감시 모드 켬")
        except Exception as e:
            log.warning("deep monitor start failed: %s", e)
    d["_alerted"] = []
    save(d)
    if d["lock_on_leave"]:
        subprocess.run(["/usr/bin/pmset", "displaysleepnow"], capture_output=True)  # 화면 끄기 = 잠금
        done.append("화면 잠금")
    guard.record("away_mode", "info", "외출 모드 시작", {"actions": ", ".join(done)}, dedupe_s=1)
    return done


def _away_watch() -> None:
    """외출 중 위험 경보·처음 보는 기기 → 전화 (30분에 한 번까지, 받지 않으면 문자)."""
    d = load()
    if not d["call_on_alert_when_away"]:
        return
    since = d["changed_at"]
    new = [e for e in guard.recent(24, limit=300)
           if e.get("ts", 0) >= since and f"{e['ts']}|{e['title']}" not in d["_alerted"]
           and (e["severity"] == "high" or e["kind"] == "new_device")]
    if not new or time.time() - d["_last_alert_call"] < 1800:
        return
    from .tools import phone
    lines = [f"{e['time'][11:16]} {e['title']}" + (f" ({e['detail'].get('ip') or e['detail'].get('reason', '')})" if e.get("detail") else "")
             for e in new[:4]]
    msg = "외출 중에 집 네트워크에서 보안 경보가 있었습니다. " + "; ".join(lines) + ". 자세한 건 자비스 화면에서 확인해 주세요."
    try:
        from . import telegram
        telegram.notify(msg)  # 텔레그램에도 바로 (전화를 못 받아도 남도록)
    except Exception:
        pass
    r = phone.call_owner(msg, "외출 중 보안 경보")  # 긴급: 밤 시간에도 건다
    d["_last_alert_call"] = time.time()
    d["_alerted"] = (d["_alerted"] + [f"{e['ts']}|{e['title']}" for e in new])[-200:]
    save(d)
    log.info("away alert call: %s", r)


# ── 귀가 ─────────────────────────────────────────────────────────
def arrive_actions() -> list[str]:
    d = load()
    done = []
    if d.get("_deep_auto"):
        try:
            from .tools import deepwatch
            deepwatch.security_deep_monitor("stop")
            done.append("관리자 감시 모드 끔")
        except Exception:
            pass
        d["_deep_auto"] = False
        save(d)
    return done


def briefing(away_since: float) -> str:
    """귀가 인사 문장 (5문장 안팎). 가져오지 못한 정보는 건너뛴다."""
    hour = time.localtime().tm_hour
    hi = "좋은 아침이에요" if hour < 11 else "어서 오세요"
    s = [f"{hi}. 집에 오신 걸 확인했어요."]
    try:
        from .tools import korea
        w = korea.get_weather("", 1)
        if isinstance(w, dict):
            n = w["now"]
            dust = w.get("fine_dust", {}).get("pm2_5_grade", "")
            s.append(f"지금 바깥은 {round(n['temp'])}도, {n['sky']}" + (f"이고 초미세먼지는 {dust}이에요." if dust else "이에요."))
    except Exception:
        pass
    try:
        from datetime import datetime
        from .tools import google
        b = google.today_board()
        if b.get("connected"):
            now = datetime.now().astimezone()
            upcoming = [e for e in b["events"] if not e["all_day"] and datetime.fromisoformat(e["start"]) > now]
            todo = [t for t in b["tasks"] if t["status"] != "completed"]
            if upcoming:
                e = upcoming[0]
                t = datetime.fromisoformat(e["start"])
                s.append(f"오늘 남은 일정은 {len(upcoming)}개이고, 다음은 {t.hour}시" + (f" {t.minute}분" if t.minute else "") + f" {e['title']}이에요.")
            else:
                s.append("오늘 남은 일정은 없어요.")
            if todo:
                s.append(f"할 일이 {len(todo)}개 남아 있어요.")
            unread = google._service("gmail", "v1").users().messages().list(
                userId="me", q="is:unread in:inbox newer_than:1d", maxResults=50).execute().get("resultSizeEstimate", 0)
            if unread:
                s.append(f"오늘 온 안 읽은 메일이 {unread}통 있어요.")
    except Exception as e:
        log.info("briefing google skipped: %s", e)
    evs = [e for e in guard.recent(48, limit=300) if e.get("ts", 0) >= away_since and e["severity"] in ("high", "medium")]
    if evs:
        last = re.split(r"[.(]", evs[-1]["title"])[0].strip()
        s.append(f"외출하신 동안 보안 기록이 {len(evs)}건 있었어요. 가장 최근 기록은 '{last}'이에요.")
    elif away_since:
        s.append("외출하신 동안 보안 이상은 없었어요.")
    return " ".join(s)


def status() -> dict:
    d = load()
    if d.get("_blind_since"):
        blind = ("네트워크 정보를 못 받고 있어서 귀가 감지가 멈춰 있음. 시스템 설정 › 개인정보 보호 및 보안 › "
                 "로컬 네트워크에서 JARVIS를 켜야 함.")
    else:
        blind = None
    return {"registered": bool(d["phone_mac"]), "detection_paused": blind, "state": {"home": "집", "away": "외출", "unknown": "확인 중"}[d["state"]],
            "since": time.strftime("%m-%d %H:%M", time.localtime(d["changed_at"])) if d["changed_at"] else None,
            "phone_ip": d["phone_ip"] or None,
            "last_seen": time.strftime("%H:%M", time.localtime(d["last_seen"])) if d["last_seen"] else None,
            "settings": {k: d[k] for k in ("away_after_min", "greet", "lock_on_leave", "pause_music_on_leave",
                                           "deep_monitor_when_away", "call_on_alert_when_away")}}


def register(ip: str = "") -> dict | str:
    """휴대폰 등록. ip를 주면 그 주소의 기기로, 없으면 후보를 돌려준다."""
    from .tools import netguard
    table = netguard._arp()
    gw, itf = netguard._gateway()
    me, _ = netguard._my_net(itf)
    if ip:
        ip = ip.strip()
        mac = table.get(ip)
        if not mac:
            (_snap_dir() / "probe").write_text(ip + "\n")
            (_snap_dir() / "req").touch()
            time.sleep(3)
            mac = netguard._arp().get(ip)
        if not mac:
            return f"{ip} 주소의 기기를 찾지 못했어요. 휴대폰이 집 와이파이에 연결돼 있는지, 주소가 맞는지 확인해 주세요."
        with _lock:
            d = load()
            d.update(phone_mac=mac, phone_ip=ip, state="home", last_seen=time.time(), changed_at=time.time())
            save(d)
            _set_probe(d)
        events.emit("presence", state="home", since=time.strftime("%H:%M"))
        random = int(mac.split(":")[0], 16) & 2 == 2
        return {"registered": True, "ip": ip, "mac_type": "임의(개인정보 보호) 주소" if random else "고정 주소",
                "note": "임의 주소도 이 와이파이에서는 보통 그대로 유지돼요. 귀가 감지가 자꾸 틀리면 휴대폰의 이 와이파이 설정에서 "
                        "'MAC 주소 유형'을 '휴대전화 MAC'으로 바꿔 주세요." if random else ""}
    base = netguard._load()
    cands = [{"ip": i, "random_mac": int(m.split(":")[0], 16) & 2 == 2, "known_before": m in base.get("devices", {})}
             for i, m in sorted(table.items(), key=lambda x: [int(p) for p in x[0].split(".")]) if i not in (gw, me)]
    return {"registered": False, "candidates": cands,
            "how_to_find_phone_ip": "안드로이드: 설정 › 연결 › Wi-Fi › 연결된 와이파이 옆 톱니바퀴 › (자세히 보기) › IP 주소. "
                                    "그 숫자를 말하거나 입력해 주세요."}
