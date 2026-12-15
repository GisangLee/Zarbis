"""자비스 자가 점검: 하루 한 번(07:00) + 켜질 때 + 요청할 때, 부품을 하나씩 직접 시험한다.
Claude 를 쓰지 않고 코드로만 검사한다. 고칠 수 있는 건 직접 고치고(휴대폰 재연결, Ollama 켜기),
사람이 해야 하는 것만 알린다. 급한 것(1~2일 안 만료, 반나절 넘게 끊김, 한도 걸림)은 바로 알린다.

결과: data/selfcheck.json  (state: last_run, results, expiries, alerted, google_rt)
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import date, datetime
from pathlib import Path

import httpx

from .config import DATA_DIR, GOOGLE_TOKEN

log = logging.getLogger("jarvis.selfcheck")
STATE = DATA_DIR / "selfcheck.json"
LOG_FILE = Path.home() / "Library" / "Logs" / "JARVIS" / "jarvis.log"
SNAP = Path(os.environ.get("JARVIS_SNAP_DIR") or Path.home() / ".jarvis" / "snap")
RUN_AT = (7, 0)  # 아침 브리핑(07:20) 직전
GOOGLE_TESTING_DAYS = 7  # Google OAuth 앱이 '테스트' 상태면 새로고침 토큰이 7일 뒤 만료
_lock = threading.Lock()
http = httpx.Client(timeout=10, headers={"User-Agent": "jarvis-voice-assistant/0.1"})

OK, WARN, BAD = "ok", "warn", "bad"

# 주인이 직접 정하는 만료일 (말로 바꿀 수 있음)
DEFAULT_EXPIRIES = {
    "KAT 전화 체험": "2026-12-20",
    "KAT API 키": "2027-12-13",
}


def load() -> dict:
    try:
        d = json.loads(STATE.read_text())
    except Exception:
        d = {}
    d.setdefault("expiries", dict(DEFAULT_EXPIRIES))
    d.setdefault("alerted", {})
    d.setdefault("results", [])
    d.setdefault("last_run", 0)
    d.setdefault("last_daily", "")
    return d


def save(d: dict) -> None:
    STATE.write_text(json.dumps(d, ensure_ascii=False, indent=1))
    STATE.chmod(0o600)


def _r(group: str, name: str, status: str, detail: str, fix: str = "", urgent: bool = False,
       fixed: str = "") -> dict:
    return {"group": group, "name": name, "status": status, "detail": detail, "fix": fix,
            "urgent": urgent, "fixed": fixed}


def _ago(ts: float) -> str:
    s = time.time() - ts
    if s < 120:
        return "방금"
    if s < 3600:
        return f"{int(s // 60)}분 전"
    if s < 86400 * 2:
        return f"{s / 3600:.0f}시간 전"
    return f"{s / 86400:.0f}일 전"


def _days_left(day: str) -> int:
    return (date.fromisoformat(day) - date.today()).days


def _guard(group: str, name: str):
    """점검 하나가 터져도 나머지는 계속."""
    def deco(fn):
        def run(*a, **kw):
            try:
                return fn(*a, **kw)
            except Exception as e:
                log.exception("check %s failed", name)
                return _r(group, name, BAD, f"점검 중 오류: {str(e)[:120]}")
        run.__name__ = fn.__name__
        return run
    return deco


# ---------------------------------------------------------------- 로그인·만료
@_guard("로그인·만료", "Google")
def check_google(d: dict) -> dict:
    from .tools import google
    if not GOOGLE_TOKEN.exists():
        return _r("로그인·만료", "Google", BAD, "로그인 안 됨", "\"구글 로그인해줘\"라고 말씀하세요.", urgent=True)
    rt = json.loads(GOOGLE_TOKEN.read_text()).get("refresh_token", "")
    h = hashlib.sha256(rt.encode()).hexdigest()[:16]
    g = d.setdefault("google_rt", {})
    if g.get("hash") != h:  # 새로 로그인함 → 발급 시각 기록. 처음 보는 토큰이면 파일 생성 시각으로 추정
        born = GOOGLE_TOKEN.stat().st_birthtime if not g else time.time()
        g.update(hash=h, issued=born, published=False)
    creds = google.load_credentials()
    if not creds or not creds.valid:
        return _r("로그인·만료", "Google", BAD, "토큰 새로고침 실패 (만료 또는 취소)",
                  "\"구글 로그인해줘\"라고 말씀하세요.", urgent=True)
    age = (time.time() - g["issued"]) / 86400
    if age > GOOGLE_TESTING_DAYS + 0.5:
        g["published"] = True  # 7일이 지났는데도 된다 → 테스트 모드가 아님
    if g.get("published"):
        return _r("로그인·만료", "Google", OK, "정상 (만료 없음)")
    left = GOOGLE_TESTING_DAYS - age
    when = datetime.fromtimestamp(g["issued"] + GOOGLE_TESTING_DAYS * 86400).strftime("%m/%d %H:%M")
    if left <= 2:
        return _r("로그인·만료", "Google", WARN, f"{when} 만료 예정 ({max(left, 0):.1f}일 남음, 테스트 모드)",
                  "\"구글 로그인해줘\"라고 하시면 다시 7일이 늘어나요. 영구로 하려면 Google 앱을 게시하세요.",
                  urgent=left <= 1)
    return _r("로그인·만료", "Google", OK, f"정상, {when} 만료 예정 (테스트 모드)")


@_guard("로그인·만료", "KAT 전화")
def check_kat(d: dict) -> dict:
    from .tools import phone
    if phone.missing():
        return _r("로그인·만료", "KAT 전화", WARN, "설정 안 됨: " + ", ".join(phone.missing()))
    nums = phone._req("GET", "/numbers")
    items = nums if isinstance(nums, list) else nums.get("numbers") or nums.get("data") or []
    return _r("로그인·만료", "KAT 전화", OK, f"키 정상, 번호 {len(items) or '확인됨'}")


@_guard("로그인·만료", "Claude")
def check_claude(d: dict) -> dict:
    exe = shutil.which("claude") or str(Path.home() / ".local" / "bin" / "claude")
    p = subprocess.run([exe, "auth", "status"], capture_output=True, text=True, timeout=30)
    out = (p.stdout + p.stderr).lower()
    if p.returncode != 0 or "not logged" in out or "logged out" in out:
        return _r("로그인·만료", "Claude", BAD, "로그인 안 됨", "Mac 에서 claude auth login 이 필요해요.", urgent=True)
    try:
        u = json.loads((DATA_DIR / "claude_usage.json").read_text())
    except Exception:
        return _r("로그인·만료", "Claude", OK, "로그인됨")
    parts, status, urgent = [], OK, False
    for key, label in (("five_hour", "5시간"), ("seven_day", "7일")):
        w = u.get(key) or {}
        util = w.get("utilization")
        if util is None:
            continue
        reset = datetime.fromtimestamp(w["resetsAt"]).strftime("%m/%d %H:%M") if w.get("resetsAt") else "?"
        parts.append(f"{label} {util:.0%}")
        if w.get("status") not in (None, "allowed"):
            status, urgent = BAD, True
            parts[-1] += f" (한도 걸림, {reset} 풀림)"
        elif util >= 0.8 and status == OK:
            status = WARN
            parts[-1] += f" ({reset} 초기화)"
    return _r("로그인·만료", "Claude", status, "로그인됨, 사용량 " + ", ".join(parts), urgent=urgent,
              fix="한도 중엔 로컬 AI가 대신 답해요." if status == BAD else "")


def check_expiries(d: dict) -> list[dict]:
    out = []
    for name, day in sorted(d["expiries"].items(), key=lambda kv: kv[1]):
        try:
            left = _days_left(day)
        except ValueError:
            continue
        if left < 0:
            out.append(_r("로그인·만료", name, BAD, f"{day} 만료됨", urgent=False))
        elif left <= 7:
            out.append(_r("로그인·만료", name, WARN, f"{day} 만료 ({left}일 남음)", urgent=left <= 2))
        else:
            out.append(_r("로그인·만료", name, OK, f"{day} 만료 ({left}일 남음)"))
    return out


# ---------------------------------------------------------------- 외부 키
@_guard("외부 서비스", "카카오")
def check_kakao(d: dict) -> dict:
    from .config import KAKAO_REST_API_KEY
    if not KAKAO_REST_API_KEY:
        return _r("외부 서비스", "카카오", WARN, "키 없음")
    r = http.get("https://dapi.kakao.com/v2/local/search/address.json", params={"query": "서울시청", "size": 1},
                 headers={"Authorization": f"KakaoAK {KAKAO_REST_API_KEY}"})
    return _r("외부 서비스", "카카오", OK if r.status_code == 200 else BAD,
              "정상" if r.status_code == 200 else f"응답 {r.status_code}")


@_guard("외부 서비스", "ODsay")
def check_odsay(d: dict) -> dict:
    from .config import ODSAY_API_KEY
    if not ODSAY_API_KEY:
        return _r("외부 서비스", "ODsay", WARN, "키 없음")
    r = http.get("https://api.odsay.com/v1/api/searchStation", params={"stationName": "서울역", "apiKey": ODSAY_API_KEY},
                 headers={"Referer": "http://localhost"})
    j = r.json()
    if "error" in j:
        err = j["error"][0] if isinstance(j["error"], list) else j["error"]
        return _r("외부 서비스", "ODsay", BAD, f"오류: {str(err.get('message') or err)[:80]}")
    return _r("외부 서비스", "ODsay", OK, "정상")


@_guard("외부 서비스", "서울 지하철")
def check_seoul(d: dict) -> dict:
    from .config import SEOUL_API_KEY
    if not SEOUL_API_KEY:
        return _r("외부 서비스", "서울 지하철", WARN, "키 없음")
    r = http.get(f"http://swopenapi.seoul.go.kr/api/subway/{SEOUL_API_KEY}/json/realtimeStationArrival/0/1/서울")
    j = r.json()
    code = (j.get("errorMessage") or j.get("RESULT") or {}).get("code", "")
    ok = code in ("INFO-000", "INFO-200")
    return _r("외부 서비스", "서울 지하철", OK if ok else BAD, "정상" if ok else f"오류 {code}")


@_guard("외부 서비스", "텔레그램")
def check_telegram(d: dict) -> dict:
    from . import telegram
    if not telegram.enabled():
        return _r("외부 서비스", "텔레그램", WARN, "토큰 없음")
    try:
        ok = bool(telegram._api("getMe").get("id"))
    except RuntimeError:
        ok = False
    paired = telegram.owner_id() is not None
    return _r("외부 서비스", "텔레그램", OK if ok and paired else (WARN if ok else BAD),
              "정상" if ok and paired else ("주인과 연결 안 됨" if ok else "토큰 오류"))


@_guard("외부 서비스", "Spotify")
def check_spotify(d: dict) -> dict:
    from .tools import spotify
    if not spotify.is_configured():
        return _r("외부 서비스", "Spotify", WARN, "설정 안 됨")
    if not spotify.is_connected():
        return _r("외부 서비스", "Spotify", WARN, "로그인 필요", "\"스포티파이 로그인해줘\"라고 말씀하세요.")
    return _r("외부 서비스", "Spotify", OK, "정상")


# ---------------------------------------------------------------- 자비스 안쪽
@_guard("자비스", "로컬 AI")
def check_ollama(d: dict) -> dict:
    from . import local_llm
    if local_llm.available():
        return _r("자비스", "로컬 AI", OK, f"정상 ({local_llm.MODEL})")
    brew = shutil.which("brew") or "/opt/homebrew/bin/brew"
    subprocess.run([brew, "services", "start", "ollama"], capture_output=True, timeout=60)
    for _ in range(10):
        time.sleep(2)
        if local_llm.available():
            return _r("자비스", "로컬 AI", OK, "꺼져 있어서 다시 켰어요", fixed="Ollama 다시 켬")
    return _r("자비스", "로컬 AI", BAD, "꺼져 있고 다시 켜지 못함", "Claude 한도 중 예비 답변과 메일 분류가 멈춰요.")


@_guard("자비스", "메일 감시")
def check_mail(d: dict) -> dict:
    last = json.loads((DATA_DIR / "mailwatch.json").read_text()).get("last", 0)
    age = time.time() - last
    st = OK if age < 3600 else (WARN if age < 6 * 3600 else BAD)
    return _r("자비스", "메일 감시", st, f"마지막 확인 {_ago(last)}", urgent=age > 12 * 3600)


@_guard("자비스", "휴대폰")
def check_phone(d: dict) -> dict:
    from .tools import android
    saved = android._load()
    if not saved.get("serial"):
        return _r("자비스", "휴대폰", WARN, "연결한 적 없음")
    serial = android._serial()  # 끊겼으면 여기서 다시 붙인다
    try:
        last = json.loads((DATA_DIR / "phonefeed.json").read_text()).get("last_ok", 0)
    except Exception:
        last = 0
    age = time.time() - last
    if serial:
        fixed = "다시 연결함" if age > 600 else ""
        return _r("자비스", "휴대폰", OK, f"연결됨, 문자 확인 {_ago(last) if last else '아직 없음'}", fixed=fixed)
    st = WARN if age < 12 * 3600 else BAD
    return _r("자비스", "휴대폰", st, f"끊김, 마지막 문자 확인 {_ago(last) if last else '없음'}",
              "휴대폰 개발자 옵션에서 무선 디버깅을 켜 주세요.", urgent=age > 12 * 3600)


@_guard("자비스", "네트워크 수집기")
def check_collector(d: dict) -> dict:
    f = SNAP / "arpx.txt"
    if not f.exists():
        return _r("자비스", "네트워크 수집기", BAD, "자료 없음")
    age = time.time() - f.stat().st_mtime
    st = OK if age < 600 else BAD
    return _r("자비스", "네트워크 수집기", st, f"마지막 수집 {_ago(f.stat().st_mtime)}",
              "" if st == OK else "귀가 감지와 보안 감시가 멈췄어요. ./jarvis.sh restart 가 필요해요.")


@_guard("자비스", "아침·저녁 루틴")
def check_routines(d: dict) -> dict:
    from . import routines
    rd = routines.load()
    today = date.today().isoformat()
    now = datetime.now()
    wh, wm = routines._hm(rd.get("wake") or "07:20")
    issues = []
    if rd.get("morning") and wh * 60 + wm + 40 <= now.hour * 60 + now.minute < 12 * 60 \
            and rd.get("_morning_done") != today:
        issues.append("오늘 아침 브리핑 안 됨")
    last_eve = rd.get("_evening_done", "")
    if rd.get("evening") and last_eve and (date.today() - date.fromisoformat(last_eve)).days > 1:
        issues.append(f"저녁 정리 마지막 {last_eve}")
    return _r("자비스", "아침·저녁 루틴", WARN if issues else OK,
              ", ".join(issues) or f"아침 {rd.get('_morning_done') or '-'}, 저녁 {last_eve or '-'} 실행됨")


ERR_LINE = re.compile(r"(\w+(Error|Exception)\b:|\bfailed\b|\bERROR\b)")


@_guard("자비스", "오류 기록")
def check_errors(d: dict) -> dict:
    """로그에 시각이 없어서, 지난번 읽은 곳부터 새 줄만 세고 24시간치를 굴려서 합친다."""
    if not LOG_FILE.exists():
        return _r("자비스", "오류 기록", OK, "로그 없음")
    size = LOG_FILE.stat().st_size
    if "log_pos" not in d:  # 처음엔 시각을 모르는 옛 기록은 세지 않고 지금부터 센다
        d["log_pos"] = size
    pos = d["log_pos"]
    if pos > size or size - pos > 20_000_000:
        pos = max(0, size - 2_000_000)
    counts: dict[str, int] = {}
    with LOG_FILE.open("rb") as f:
        f.seek(pos)
        for raw in f:
            line = raw.decode(errors="replace").strip()
            if line.startswith(("INFO:", "Traceback", "File ", "SECURITY")) or not ERR_LINE.search(line):
                continue
            key = re.sub(r"\d+", "#", line)[:80]
            counts[key] = counts.get(key, 0) + 1
    d["log_pos"] = size
    hist = [h for h in d.get("err_hist", []) if h["ts"] > time.time() - 86400]
    if counts:
        hist.append({"ts": time.time(), "counts": counts})
    d["err_hist"] = hist
    total: dict[str, int] = {}
    for h in hist:
        for k, v in h["counts"].items():
            total[k] = total.get(k, 0) + v
    n = sum(total.values())
    if not n:
        return _r("자비스", "오류 기록", OK, "최근 하루 오류 없음")
    top = max(total.items(), key=lambda kv: kv[1])
    st = WARN if n >= 30 or top[1] >= 15 else OK
    return _r("자비스", "오류 기록", st, f"최근 하루 {n}건 (가장 많은 것: {top[0][:60]} {top[1]}회)")


@_guard("자비스", "파일 백신")
def check_filescan(d: dict) -> dict:
    from . import filescan
    if not filescan._exe("clamscan"):
        return _r("자비스", "파일 백신", BAD, "ClamAV 없음", "brew install clamav 가 필요해요.")
    st = filescan._load(filescan.STATE, {})
    upd = st.get("db_updated", 0)
    if st.get("db_result") not in (None, "ok"):
        return _r("자비스", "파일 백신", WARN, f"바이러스 정보 갱신 실패: {st['db_result'][:60]}")
    if upd and time.time() - upd > 3 * 86400:
        return _r("자비스", "파일 백신", WARN, f"바이러스 정보 {_ago(upd)} 갱신")
    return _r("자비스", "파일 백신", OK, f"정상, 지금까지 새 파일 {st.get('scanned', 0)}개 검사")


@_guard("자비스", "자료 색인")
def check_docindex(d: dict) -> dict:
    from . import docindex
    s = docindex.status()
    if s["running"]:
        return _r("자비스", "자료 색인", OK, f"색인 중, 문서 {s['files_read']}개, 의미 검색 {s['meaning_search_ready_percent']}%")
    if not s["files_read"]:
        return _r("자비스", "자료 색인", WARN, "색인된 문서 없음")
    st = OK if s["meaning_search_ready_percent"] >= 99 else WARN
    return _r("자비스", "자료 색인", st, f"문서 {s['files_read']}개, 의미 검색 {s['meaning_search_ready_percent']}%")


# ---------------------------------------------------------------- Mac
@_guard("Mac", "디스크")
def check_disk(d: dict) -> dict:
    u = shutil.disk_usage(str(Path.home()))
    free = u.free / 1e9
    st = OK if free > 30 else (WARN if free > 10 else BAD)
    return _r("Mac", "디스크", st, f"{free:.0f}GB 남음", "" if st == OK else "\"디스크 용량 분석해줘\"라고 말씀하세요.",
              urgent=free < 5)


@_guard("Mac", "전원·잠자기")
def check_power(d: dict) -> dict:
    batt = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=10).stdout
    cfg = subprocess.run(["pmset", "-g"], capture_output=True, text=True, timeout=10).stdout
    ac = "AC Power" in batt
    m = re.search(r"(\d+)%", batt)
    pct = int(m.group(1)) if m else 100
    nosleep = bool(re.search(r"SleepDisabled\s+1", cfg))
    issues = []
    if not nosleep:
        issues.append("잠자기 끄기가 풀림 (잠들면 휴대폰 접속이 끊겨요)")
    if not ac:
        issues.append(f"배터리 사용 중 {pct}%")
    st = OK if not issues else (BAD if (not ac and pct < 20) else WARN)
    return _r("Mac", "전원·잠자기", st, ", ".join(issues) or f"충전기 연결, {pct}%, 잠자기 꺼짐",
              "충전기를 연결해 주세요." if not ac else "", urgent=not ac and pct < 20)


CHECKS = [check_google, check_kat, check_claude, check_kakao, check_odsay, check_seoul, check_telegram,
          check_spotify, check_ollama, check_mail, check_phone, check_collector, check_filescan, check_docindex, check_routines, check_errors,
          check_disk, check_power]
QUICK = {"check_ollama", "check_mail", "check_phone", "check_collector", "check_disk", "check_power",
         "check_google", "check_claude"}


def run(quick: bool = False) -> dict:
    """모든 점검을 돌려 저장하고 결과를 돌려준다."""
    with _lock:
        d = load()
        results = [c(d) for c in CHECKS if not quick or c.__name__ in QUICK] + check_expiries(d)
        d["results"], d["last_run"] = results, time.time()
        save(d)
    bad = [r for r in results if r["status"] == BAD]
    warn = [r for r in results if r["status"] == WARN]
    log.info("selfcheck%s: %d ok, %d warn, %d bad", " (quick)" if quick else "",
             len(results) - len(bad) - len(warn), len(warn), len(bad))
    return {"checked_at": datetime.now().strftime("%m/%d %H:%M"), "ok": len(results) - len(bad) - len(warn),
            "warn": warn, "bad": bad, "fixed": [f"{r['name']}: {r['fixed']}" for r in results if r["fixed"]],
            "all": results}


def _line(r: dict) -> str:
    return f"{r['name']} {r['detail']}" + (f". {r['fix']}" if r["fix"] else "")


def problems_text(results: list[dict] | None = None) -> str:
    rs = results if results is not None else load()["results"]
    probs = [r for r in rs if r["status"] in (BAD, WARN)]
    if not probs:
        return ""
    probs.sort(key=lambda r: (r["status"] != BAD, not r["urgent"]))
    return " ".join(_line(r) + ("." if not r["fix"] else "") for r in probs[:4])


def morning_line() -> str:
    """아침 브리핑에 넣을 한 줄 (문제 없으면 빈 문자열)."""
    d = load()
    if time.time() - d["last_run"] > 6 * 3600:
        return ""
    t = problems_text(d["results"])
    return f"자비스 점검 결과예요. {t}" if t else ""


def _alert_urgent(results: list[dict]) -> None:
    from . import notify
    d = load()
    today = date.today().isoformat()
    fresh = [r for r in results if r["urgent"] and r["status"] in (BAD, WARN)
             and d["alerted"].get(r["name"]) != today]
    if not fresh:
        return
    for r in fresh:
        d["alerted"][r["name"]] = today
    save(d)
    text = " ".join(_line(r) + ("." if not r["fix"] else "") for r in fresh)
    notify.deliver("🛠 자비스 점검", text, background=True)


def daily_due() -> bool:
    now = datetime.now()
    return load()["last_daily"] != date.today().isoformat() and (now.hour, now.minute) >= RUN_AT and now.hour < 23


def tick(startup: bool = False) -> None:
    """서버 루프에서 호출: 켜질 때 빠른 점검, 매일 07:00 전체 점검, 그 사이엔 1시간마다 빠른 점검."""
    d = load()
    if startup:
        res = run(quick=True)
    elif daily_due():
        d["last_daily"] = date.today().isoformat()
        save(d)
        res = run()
    elif time.time() - d["last_run"] >= 3600:
        res = run(quick=True)
    else:
        return
    _alert_urgent(res["all"])


def register_tools() -> None:
    from .tools import mcp

    @mcp.tool()
    def jarvis_selfcheck(quick: bool = False) -> dict:
        """Check JARVIS's own health: logins and expiries (Google, KAT, Claude usage), API keys, local AI,
        mail watcher, phone link, network collector, routines, recent errors, disk, power/sleep.
        Fixes what it can (reconnects phone, restarts Ollama). Use for "자비스 상태 점검해줘", "고장 난 거 있어?"."""
        res = run(quick=quick)
        return {k: res[k] for k in ("checked_at", "ok", "warn", "bad", "fixed")}

    @mcp.tool()
    def jarvis_set_expiry(name: str, day: str = "") -> str:
        """Set or remove a due date JARVIS watches (e.g. a trial or API key end date). day='YYYY-MM-DD', empty removes."""
        d = load()
        if not day:
            d["expiries"].pop(name, None)
            save(d)
            return f"'{name}' 만료일 감시를 뺐어요."
        date.fromisoformat(day)
        d["expiries"][name] = day
        save(d)
        return f"'{name}' 만료일을 {day}로 저장했어요."


_health_cache: tuple[float, dict] = (0.0, {})


def health() -> dict:
    """화면 표시용 요약 (파일은 30초에 한 번만 읽음)."""
    global _health_cache
    if time.time() - _health_cache[0] < 30:
        return _health_cache[1]
    d = load()
    rs = d["results"]
    h = {"ok": sum(r["status"] == OK for r in rs), "warn": sum(r["status"] == WARN for r in rs),
         "bad": sum(r["status"] == BAD for r in rs),
         "issues": [{"name": r["name"], "status": r["status"]} for r in rs if r["status"] != OK][:4],
         "at": datetime.fromtimestamp(d["last_run"]).strftime("%H:%M") if d["last_run"] else ""}
    _health_cache = (time.time(), h)
    return h
