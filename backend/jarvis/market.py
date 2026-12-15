"""환율·주식 시세와 알림. 무료 공개 시세만 읽는다 (로그인·매매 없음).

- 네이버 증권(국내·미국 주식, 지수, 하나은행 환율, 금·유가), 코인은 업비트. 네이버가 안 되면 야후로 다시 확인.
- 알림: 값에 닿으면 한 번 알리고 끝. 등락률 알림은 하루 한 번씩 계속. 자는 시간에는 말하지 않고 텔레그램으로만.
- 상태: data/market.json
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta

import httpx

from .config import DATA_DIR

log = logging.getLogger("jarvis.market")
STATE = DATA_DIR / "market.json"
UA = {"User-Agent": "Mozilla/5.0", "Accept-Language": "ko-KR"}
_lock = threading.RLock()

FX, IDX, MI = "fx", "index", "indicator"
ALIAS = {  # 말로 부르는 이름 → (종류, 코드, 이름, 주소)
    **{k: (FX, "FX_USDKRW", "달러 환율", "") for k in ("달러", "미국달러", "달러환율", "환율", "원달러", "usd", "미국환율")},
    **{k: (FX, "FX_JPYKRW", "엔화 환율(100엔)", "") for k in ("엔", "엔화", "일본엔", "엔화환율", "jpy", "일본환율")},
    **{k: (FX, "FX_EURKRW", "유로 환율", "") for k in ("유로", "유로화", "유로환율", "eur")},
    **{k: (FX, "FX_CNYKRW", "위안 환율", "") for k in ("위안", "위안화", "위안환율", "cny", "중국환율")},
    **{k: (FX, "FX_GBPKRW", "파운드 환율", "") for k in ("파운드", "영국파운드", "gbp")},
    **{k: (FX, "FX_CHFKRW", "스위스 프랑 환율", "") for k in ("프랑", "스위스프랑", "chf")},
    "네이버": ("kr", "035420", "네이버", ""),
    "코스피": (IDX, "KOSPI", "코스피", ""), "코스닥": (IDX, "KOSDAQ", "코스닥", ""),
    "나스닥": (IDX, ".IXIC", "나스닥", ""), "나스닥100": (IDX, ".NDX", "나스닥 100", ""),
    **{k: (IDX, ".INX", "S&P 500", "") for k in ("s&p", "s&p500", "sp500", "에스앤피", "에스앤피500", "에센피500")},
    **{k: (IDX, ".DJI", "다우존스", "") for k in ("다우", "다우존스")},
    **{k: (MI, "metals/M04020000", "국내 금(1그램)", "") for k in ("금", "금값", "금시세", "국내금")},
    **{k: (MI, "metals/GCcv1", "국제 금(1온스)", "") for k in ("국제금", "국제금값")},
    **{k: (MI, "energy/CLcv1", "WTI 유가(1배럴)", "") for k in ("유가", "국제유가", "wti", "기름값")},
}
UNIT = {"KRW": "원", "USD": "달러", "JPY": "엔", "CNY": "위안", "HKD": "홍콩달러", "EUR": "유로", "point": "포인트"}


def _load() -> dict:
    try:
        d = json.loads(STATE.read_text())
    except (OSError, ValueError):
        d = {}
    return {"alerts": [], "watch": [], "next_id": 1, "fail_since": 0, "fail_told": "", **d}


def _save(d: dict) -> None:
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1))
    tmp.chmod(0o600)
    tmp.replace(STATE)


def _get(url: str, **params) -> dict | list:
    r = httpx.get(url, params=params or None, headers=UA, timeout=10, follow_redirects=True)
    r.raise_for_status()
    return r.json()


def _key(s: str) -> str:
    return re.sub(r"\s+", "", s).lower()


# ── 종목 찾기 ───────────────────────────────────────────────────
def resolve(name: str) -> dict | list[str]:
    """이름 → {kind, code, name}. 여러 개로 헷갈리면 후보 이름 목록 (없으면 빈 목록)."""
    k = _key(name)
    k = re.sub(r"(주가|주식|시세|지수|환율)$", "", k) or k
    hit = ALIAS.get(_key(name)) or ALIAS.get(k)
    if hit:
        return {"kind": hit[0], "code": hit[1], "name": hit[2]}
    q = k if k != _key(name) else name.strip()
    items = _get("https://ac.stock.naver.com/ac", q=q, target="stock,index,marketindicator,coin").get("items", [])
    out = []
    for i in items:
        code, url = i.get("reutersCode", ""), i.get("url", "")
        if i["category"] == "stock":
            out.append({"kind": "kr" if url.startswith("/domestic") else "world", "code": code, "name": i["name"], "market": i["typeName"]})
        elif i["category"] == "index" and "futures" not in url:
            out.append({"kind": IDX, "code": code, "name": i["name"], "market": "지수"})
        elif i["category"] == "coin" and i["typeCode"] == "UPBIT":
            out.append({"kind": "coin", "code": url.rsplit("/", 1)[-1], "name": i["name"], "market": "업비트"})
        elif i["category"] == "marketindicator":
            kind = (FX, code) if i["typeCode"] == "exchange" else (MI, f"{i['typeCode']}/{code}")
            out.append({"kind": kind[0], "code": kind[1], "name": i["name"], "market": "시장지표"})
    exact = [o for o in out if _key(o["name"]) == k or _key(o["code"].split(".")[0]) == k]
    if exact:
        return exact[0]
    if len(out) == 1:
        return out[0]
    tail = [o for o in out if _key(o["name"]).endswith(k)]  # "하이닉스" → SK하이닉스
    if tail and tail[0] is out[0] and len(tail) == 1:
        return out[0]
    if out and k not in _key(out[0]["name"]) and not any(k in _key(o["name"]) for o in out):
        return out[0]  # "삼전" 같은 줄임말: 검색 1순위
    return [f"{o['name']} ({o['market']})" for o in out[:5]]


# ── 시세 ────────────────────────────────────────────────────────
def _num(s) -> float:
    return float(str(s).replace(",", ""))


def _naver(s: dict) -> dict:
    kind, code = s["kind"], s["code"]
    if kind == "coin":
        d = _get("https://api.upbit.com/v1/ticker", markets=f"KRW-{code}")[0]
        return {"price": d["trade_price"], "change_pct": round(d["signed_change_rate"] * 100, 2), "currency": "KRW", "open": True,
                "at": datetime.fromtimestamp(d["timestamp"] / 1000).astimezone().isoformat(), "delay": "실시간"}
    if kind == FX:
        d = _get(f"https://api.stock.naver.com/marketindex/exchange/{code}")["exchangeInfo"]
        cur = "KRW" if code.endswith("KRW") else "point"
    elif kind == MI:
        d = _get(f"https://api.stock.naver.com/marketindex/{code}")
        d = d.get("exchangeInfo", d)
        cur = "KRW" if str(d.get("unit", "")).startswith("원") else "USD"
    elif kind == IDX:
        d = _get(f"https://api.stock.naver.com/index/{code}/basic" if code.startswith(".") else f"https://m.stock.naver.com/api/index/{code}/basic")
        cur = "point"
    elif kind == "kr":
        d = _get(f"https://m.stock.naver.com/api/stock/{code}/basic")
        cur = "KRW"
    else:
        d = _get(f"https://api.stock.naver.com/stock/{code}/basic")
        c = d.get("currencyType") or "USD"
        cur = c.get("code", "USD") if isinstance(c, dict) else c
    return {"price": _num(d["closePrice"]), "change_pct": _num(d.get("fluctuationsRatio") or 0), "currency": cur,
            "open": d.get("marketStatus") == "OPEN", "at": d.get("localTradedAt", ""), "delay": d.get("delayTimeName") or "실시간"}


def _yahoo(s: dict) -> dict:
    kind, code = s["kind"], s["code"]
    sym = {"KOSPI": "^KS11", "KOSDAQ": "^KQ11", ".IXIC": "^IXIC", ".INX": "^GSPC", ".DJI": "^DJI", ".NDX": "^NDX",
           "metals/GCcv1": "GC=F", "energy/CLcv1": "CL=F"}.get(code)
    scale = 1.0
    if kind == FX and code.endswith("KRW"):
        sym, scale = f"{code[3:6]}KRW=X", 100.0 if code == "FX_JPYKRW" else 1.0
    elif kind == "world":
        sym = re.sub(r"\.(O|K|N)$", "", code)
    elif kind == "coin":
        sym = f"{code}-KRW"
    elif kind == "kr":
        sym = f"{code}.KS"
    if not sym:
        raise ValueError("야후에 없는 종목")
    m = _get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}", interval="1d", range="1d")["chart"]["result"][0]["meta"]
    p, prev = m["regularMarketPrice"] * scale, (m.get("chartPreviousClose") or m["regularMarketPrice"]) * scale
    return {"price": round(p, 4), "change_pct": round((p / prev - 1) * 100, 2), "currency": "point" if kind == IDX else m.get("currency", "KRW"),
            "open": time.time() - m["regularMarketTime"] < 1800, "delay": "최대 15분 지연",
            "at": datetime.fromtimestamp(m["regularMarketTime"]).astimezone().isoformat()}


def quote(s: dict) -> dict:
    try:
        q = _naver(s)
    except Exception as e:
        log.info("naver quote failed (%s): %s", s["code"], str(e)[:120])
        q = _yahoo(s)
    if not q["price"] > 0:
        raise ValueError("시세가 비어 있음")
    return {"name": s["name"], **q}


def say(price: float, cur: str) -> str:
    n = f"{price:,.2f}".rstrip("0").rstrip(".") if price < 10000 else f"{price:,.0f}"
    return f"{n}{UNIT.get(cur, ' ' + cur)}"


# ── 알림 ────────────────────────────────────────────────────────
def met(a: dict, q: dict) -> bool:
    v = a["value"]
    return {"above": q["price"] >= v, "below": q["price"] <= v, "rise_pct": q["change_pct"] >= v,
            "fall_pct": q["change_pct"] <= -v, "move_pct": abs(q["change_pct"]) >= v}[a["condition"]]


def describe(a: dict) -> str:
    v = a["value"]
    if a["condition"] in ("above", "below"):
        return f"{a['name']} {say(v, a['currency'])} {'이상' if a['condition'] == 'above' else '이하'}"
    return f"{a['name']} 하루 {v:g}% 이상 {({'rise_pct': '오르면', 'fall_pct': '내리면', 'move_pct': '움직이면'})[a['condition']]}"


def _asleep() -> bool:
    from . import routines
    d = routines.load()
    t = datetime.now().strftime("%H:%M")
    s, w = d["sleep"], d["wake"]
    return (s <= t < w) if s < w else (t >= s or t < w)


def _tell(title: str, text: str) -> None:
    from . import notify
    notify.deliver(title, text, voice=not _asleep(), background=True)


def _trade_day(q: dict) -> str:
    return (q.get("at") or datetime.now().isoformat())[:10]


_next: dict[str, float] = {}


def tick() -> None:
    """1분마다. 장이 열려 있으면 매번, 닫혀 있으면 10분마다 확인. 알림이 없으면 아무것도 안 부른다."""
    if not _lock.acquire(blocking=False):
        return
    try:
        d = _load()
        now = time.time()
        codes = {(a["kind"], a["code"]): a for a in d["alerts"]}
        if not codes:
            return
        ok = bad = 0
        fired: list[tuple[dict, dict]] = []
        for (kind, code), s in codes.items():
            if now < _next.get(code, 0):
                continue
            try:
                q = quote(s)
                ok += 1
            except Exception as e:
                bad += 1
                log.info("quote failed %s: %s", code, str(e)[:120])
                continue
            _next[code] = now + (50 if q["open"] else 600)
            for a in d["alerts"]:
                if (a["kind"], a["code"]) == (kind, code) and a.get("last_day") != _trade_day(q) and met(a, q):
                    fired.append((a, q))
        changed = bool(fired)
        for a, q in fired:
            if a["condition"] in ("above", "below"):
                d["alerts"].remove(a)
            else:
                a["last_day"] = _trade_day(q)
        if ok and d["fail_since"]:
            d["fail_since"], changed = 0, True
        elif bad and not ok and not d["fail_since"]:
            d["fail_since"], changed = now, True
        lost = d["fail_since"] and now - d["fail_since"] > 3600 and d["fail_told"] != time.strftime("%F")
        if lost:
            d["fail_told"], changed = time.strftime("%F"), True
        if changed:
            _save(d)  # 먼저 저장: 알림 중에 꺼져도 같은 알림을 되풀이하지 않게
        for a, q in fired:
            log.info("market alert: %s", describe(a))
            _tell("📈 시세 알림", f"{a['name']} 지금 {say(q['price'], q['currency'])}, 전날보다 {q['change_pct']:+g}%예요. "
                                 f"부탁하신 조건은 '{describe(a)}'이에요.")
        if lost:
            _tell("⚠️ 시세 알림", "한 시간 넘게 시세를 받지 못해서 시세 알림이 멈춰 있어요. 다시 되면 이어서 확인할게요.")
    finally:
        _lock.release()


def morning_line() -> str:
    parts = []
    for s in _load()["watch"]:
        try:
            q = quote(s)
            parts.append(f"{s['name']} {say(q['price'], q['currency'])} ({q['change_pct']:+g}%)")
        except Exception as e:
            log.info("watch skipped %s: %s", s["code"], str(e)[:100])
    return "관심 시세는 " + ", ".join(parts) + "예요." if parts else ""


def add_alert(name: str, condition: str, value: float) -> dict | str:
    if condition not in ("above", "below", "rise_pct", "fall_pct", "move_pct"):
        return "condition 은 above, below, rise_pct, fall_pct, move_pct 중 하나예요."
    if not 0 < value < 1e12:
        return "값이 올바르지 않아요."
    s = resolve(name)
    if isinstance(s, list):
        return {"which_one": s} if s else f"'{name}'을(를) 찾지 못했어요."
    q = quote(s)
    a = {"kind": s["kind"], "code": s["code"], "name": s["name"], "condition": condition, "value": value, "currency": q["currency"],
         "created": time.strftime("%F")}
    now = f"{say(q['price'], q['currency'])} ({q['change_pct']:+g}%)"
    if condition in ("above", "below") and met(a, q):
        return {"not_saved": "이미 조건에 닿아 있어요. 반대 방향이나 다른 값을 뜻했는지 물어보세요.", "condition": describe(a), "now": now}
    with _lock:
        d = _load()
        same = next((x for x in d["alerts"] if all(x[k] == a[k] for k in ("code", "condition", "value"))), None)
        if same:
            return {"already_set": describe(same), "alert_id": same["id"], "now": now}
        if len(d["alerts"]) >= 50:
            return "알림은 50개까지예요."
        a["id"] = d["next_id"]
        if condition.endswith("_pct") and not q["open"]:
            a["last_day"] = _trade_day(q)  # 이미 끝난 장의 등락은 알리지 않음
        d["next_id"] += 1
        d["alerts"].append(a)
        _save(d)
    _next.pop(a["code"], None)
    return {"saved": describe(a), "alert_id": a["id"], "now": now,
            "repeats": "하루 한 번씩 계속" if condition.endswith("_pct") else "한 번 알리고 끝"}


def register_tools() -> None:
    from .tools import mcp

    @mcp.tool()
    def market_quote(names: list[str]) -> list[dict]:
        """Current price of exchange rates, stocks, indexes, gold, oil or coins ("환율 얼마야?", "삼성전자 주가", "나스닥 어때?").
        names: Korean or English names or tickers, e.g. ["달러", "삼성전자", "NVDA", "코스피", "금", "비트코인"]. Yen is per 100."""
        out = []
        for n in names[:8]:
            try:
                s = resolve(n)
                if isinstance(s, list):
                    out.append({"asked": n, "which_one": s} if s else {"asked": n, "error": "찾지 못했어요."})
                    continue
                q = quote(s)
                out.append({"name": s["name"], "price": say(q["price"], q["currency"]), "change_from_previous_close": f"{q['change_pct']:+g}%",
                            "market": "열림" if q["open"] else "닫힘 (마지막 가격)", "as_of": q["at"], "delay": q["delay"]})
            except Exception as e:
                out.append({"asked": n, "error": f"시세를 받지 못했어요: {str(e)[:100]}"})
        return out

    @mcp.tool()
    def market_alert_add(name: str, condition: str, value: float) -> dict | str:
        """Alert the owner when a price is reached ("달러 1500원 넘으면 알려줘", "삼성전자 5% 떨어지면 알려줘").
        condition: above / below (value = price in that item's own currency: KRW for Korean stocks and exchange rates, USD for US
        stocks, per 100 for yen) or rise_pct / fall_pct / move_pct (value = percent in one day, positive number).
        Repeat back the saved condition and the current price."""
        try:
            return add_alert(name, condition, value)
        except Exception as e:
            return f"시세를 확인하지 못해 저장하지 않았어요: {str(e)[:120]}"

    @mcp.tool()
    def market_alerts(remove_id: int = 0) -> dict | str:
        """List price alerts and the morning watchlist, or remove one alert by id ("시세 알림 뭐 걸려 있어?", "달러 알림 꺼줘")."""
        with _lock:
            d = _load()
            if remove_id:
                a = next((x for x in d["alerts"] if x["id"] == remove_id), None)
                if not a:
                    return "그런 알림이 없어요."
                d["alerts"].remove(a)
                _save(d)
                return f"알림을 껐어요: {describe(a)}"
        return {"alerts": [{"id": a["id"], "when": describe(a), "since": a["created"]} for a in d["alerts"]],
                "morning_watchlist": [s["name"] for s in d["watch"]]}

    @mcp.tool()
    def market_watch(add: list[str] | None = None, remove: list[str] | None = None) -> dict:
        """Items whose price is read in the morning briefing ("아침마다 환율이랑 엔비디아 알려줘", "아침 시세에서 코스피 빼줘")."""
        notes = []
        found = []
        for n in add or []:
            try:
                s = resolve(n)
                if isinstance(s, list):
                    notes.append({"asked": n, "which_one": s})
                else:
                    quote(s)
                    found.append({k: s[k] for k in ("kind", "code", "name")})
            except Exception as e:
                notes.append({"asked": n, "error": str(e)[:100]})
        gone = set()
        for n in remove or []:
            s = resolve(n)
            gone.add(s["code"] if isinstance(s, dict) else n)
        with _lock:
            d = _load()
            d["watch"] = [w for w in d["watch"] if w["code"] not in gone and w["name"] not in gone]
            for s in found:
                if all(w["code"] != s["code"] for w in d["watch"]) and len(d["watch"]) < 8:
                    d["watch"].append(s)
            _save(d)
        return {"morning_watchlist": [w["name"] for w in d["watch"]], **({"notes": notes} if notes else {})}
