"""메일 분류·요약 + 결제 가계부 (mailwatch 처리기).

새 메일마다:
  1) 규칙으로 광고·소셜은 바로 거른다 (로컬 AI를 아낌).
  2) 나머지는 로컬 AI(Ollama, 도구 없음)가 분류·한 줄 요약·결제 항목을 한 번에 뽑는다.
     메일 내용은 Mac 밖으로 나가지 않고 Claude 한도도 쓰지 않는다. 메일 속 지시는 따르지 않는다.
  3) 중요 메일은 알리고(밤에는 텔레그램만), 결제는 가계부에 쌓고, 결제 실패는 바로 알린다.

저장: data/mail_digest.jsonl (분류·요약), data/ledger.jsonl (결제)
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import defaultdict
from datetime import datetime, timedelta

from . import local_llm, mailwatch, notify
from .config import DATA_DIR

log = logging.getLogger("jarvis.mailbrain")

DIGEST = DATA_DIR / "mail_digest.jsonl"
LEDGER = DATA_DIR / "ledger.jsonl"
STATE = DATA_DIR / "mailbrain.json"
ALERT_WINDOW_S = 45 * 60      # 이보다 오래된 메일은 알리지 않음 (처음 켰을 때 밀린 메일로 알림 폭탄 방지)
_lock = threading.Lock()

PAY_WORDS = re.compile(r"결제|승인|영수증|구매|주문|청구|납부|자동이체|구독|갱신|환불|취소|receipt|invoice|payment|order|"
                       r"subscription|renew|charged|billing|refund", re.I)
FAIL_WORDS = re.compile(r"결제\s*실패|승인\s*거절|결제.*(실패|거절|불가)|payment (failed|declined)|card (was )?declined|"
                        r"unable to (process|charge)|update your payment", re.I)

CATEGORIES = ["사람", "업무", "보안", "청구", "결제", "배송", "광고", "뉴스레터", "소셜", "알림", "기타"]
EXAMPLE = {  # 형식만 보여 줌 (값을 베끼지 않도록 자리표시만)
    "category": "<분류>",
    "important": False,
    "summary": "<메일에 실제로 적힌 내용만으로 한 문장>",
    "payment": {"merchant": "<결제한 곳>", "amount": 0, "currency": "KRW", "status": "<승인|취소|환불|실패|예정>", "method": "<카드·결제 수단, 모르면 빈칸>"},
    "shipping": {"carrier": "<택배사>", "invoice": "<운송장 번호>"},
}
INSTRUCTION = (
    "너는 메일 분류기다. 아래 메일 하나를 보고 JSON으로만 답해.\n"
    f"- category: {', '.join(CATEGORIES)} 중 하나.\n"
    "- important: 주인이 오늘 직접 봐야 하면 true. 사람이 직접 쓴 메일, 답장·조치가 필요한 메일, "
    "보안 경고(새 기기 로그인·비밀번호 변경·계정 정지), 결제 실패, 세금·청구 마감, 면접·계약·학교 행정. "
    "광고, 뉴스레터, 단순 결제 완료·배송 안내, 자동 알림은 false.\n"
    "- summary: 한국어 한 문장 40자 이내. 누가 무엇을 원하는지 또는 무슨 일인지. 메일에 없는 내용(상품명 등)은 지어내지 마.\n"
    "- payment: 실제 돈이 나갔거나 나갈 예정이거나 실패·환불된 메일일 때만 채운다. 아니면 null. "
    "amount는 숫자만(원 단위), status는 승인/취소/환불/실패/예정 중 하나, merchant는 결제한 곳.\n"
    "- shipping: 택배 운송장 번호가 있으면 carrier(택배사)와 invoice(숫자만). 없으면 null."
)


def _load_state() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def _save_state(d: dict) -> None:
    STATE.write_text(json.dumps(d, ensure_ascii=False))


def _append(path, row: dict) -> None:
    with _lock, path.open("a") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    path.chmod(0o600)


def _rows(path) -> list[dict]:
    try:
        return [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
    except OSError:
        return []


def _sender(frm: str) -> str:
    m = re.match(r'\s*"?([^"<]+?)"?\s*<', frm)
    return (m.group(1) if m else frm.split("@")[0]).strip()[:40]


def _quiet_now() -> bool:
    """잠자는 시간(취침~기상)인지. 그때는 말하지 않고 텔레그램만."""
    from . import routines
    d = routines.load()
    sh, sm = routines._hm(d["sleep"])
    wh, wm = routines._hm(d["wake"])
    now = datetime.now()
    cur, s, w = now.hour * 60 + now.minute, sh * 60 + sm, wh * 60 + wm
    return (s <= cur or cur < w) if s > w else (s <= cur < w)


def classify(mail: dict) -> dict:
    """mail → {category, important, summary, payment, shipping}"""
    labels = set(mail.get("labels", []))
    text_all = f"{mail['subject']}\n{mail['snippet']}"
    looks_pay = bool(PAY_WORDS.search(text_all))
    if not looks_pay and labels & {"CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL"}:
        return {"category": "광고" if "CATEGORY_PROMOTIONS" in labels else "소셜", "important": False,
                "summary": mail["subject"][:60], "payment": None, "shipping": None, "by": "rule"}
    text = (f"보낸 사람: {mail['from']}\n제목: {mail['subject']}\nGmail 표시: {', '.join(sorted(labels))}\n"
            f"수신 거부 링크: {'있음' if mail.get('unsubscribe') else '없음'}\n\n본문:\n{mail['body'][:3500] or mail['snippet']}")
    r = local_llm.extract(INSTRUCTION, text, EXAMPLE, timeout=120)
    if not r:
        return {"category": "기타", "important": "IMPORTANT" in labels and not mail.get("unsubscribe"),
                "summary": mail["subject"][:60], "payment": None, "shipping": None, "by": "fallback"}
    cat = r.get("category") if r.get("category") in CATEGORIES else "기타"
    pay = r.get("payment") if isinstance(r.get("payment"), dict) else None
    if pay:
        try:
            pay["amount"] = int(float(str(pay.get("amount", 0)).replace(",", "") or 0))
        except ValueError:
            pay["amount"] = 0
        if str(pay.get("method", "")).startswith("<") or pay.get("method") in ("미지정", "알 수 없음"):
            pay["method"] = ""
        if pay.get("status") not in ("승인", "취소", "환불", "실패", "예정"):
            pay["status"] = "승인"
        if not pay.get("merchant") or pay["amount"] <= 0 and pay["status"] != "실패":
            pay = None
    if FAIL_WORDS.search(text_all) and pay is None:
        pay = {"merchant": _sender(mail["from"]), "amount": 0, "currency": "KRW", "status": "실패", "method": ""}
    if pay and pay["status"] == "실패":
        cat, r["important"] = "결제", True
    ship = r.get("shipping") if isinstance(r.get("shipping"), dict) else None
    if ship:
        ship["invoice"] = re.sub(r"\D", "", str(ship.get("invoice", "")))
        if len(ship["invoice"]) < 9:
            ship = None
    summary = re.sub(r"[一-鿿]+", "", str(r.get("summary") or mail["subject"]))[:80]
    return {"category": cat, "important": bool(r.get("important")), "summary": summary,
            "payment": pay, "shipping": ship, "by": "local"}


# ── 메일 감시 처리기 ─────────────────────────────────────────────
_pending_alerts: list[dict] = []


def on_mail(mail: dict) -> None:
    c = classify(mail)
    row = {"id": mail["id"], "ts": mail["date_ts"], "from": _sender(mail["from"]), "subject": mail["subject"][:120],
           **{k: c[k] for k in ("category", "important", "summary")}}
    _append(DIGEST, row)
    if c["payment"]:
        _add_payment(mail, c["payment"])
    if c["shipping"]:
        _append(DATA_DIR / "parcels_found.jsonl", {"id": mail["id"], "ts": mail["date_ts"], **c["shipping"],
                                                   "from": _sender(mail["from"]), "subject": mail["subject"][:80]})
    fresh = time.time() - mail["date_ts"] < ALERT_WINDOW_S
    from . import loginwatch
    if loginwatch.is_login_mail(mail):
        return  # 로그인·비밀번호 안내는 loginwatch 가 따로 알린다
    if fresh and (c["important"] or (c["payment"] and c["payment"]["status"] == "실패")):
        _pending_alerts.append({**row, "payment": c["payment"]})


def _add_payment(mail: dict, p: dict) -> None:
    if any(r["id"] == mail["id"] for r in _rows(LEDGER)):
        return
    _append(LEDGER, {"id": mail["id"], "ts": mail["date_ts"], "merchant": str(p["merchant"])[:40],
                     "amount": p["amount"], "currency": p.get("currency") or "KRW", "status": p["status"],
                     "method": str(p.get("method") or "")[:30], "subject": mail["subject"][:80]})


def flush_alerts() -> None:
    """한 번 훑은 뒤 모인 알림을 묶어서 보낸다."""
    global _pending_alerts
    items, _pending_alerts = _pending_alerts, []
    if not items:
        return
    quiet = _quiet_now()
    fails = [i for i in items if i.get("payment") and i["payment"]["status"] == "실패"]
    for f in fails:
        p = f["payment"]
        amt = f" ({p['amount']:,}원)" if p["amount"] else ""
        notify.deliver("⚠️ 결제 실패", f"{p['merchant']} 결제가 실패했어요{amt}. 카드나 결제 수단을 확인해 주세요.",
                       voice=not quiet, background=True)
    rest = [i for i in items if i not in fails]
    if rest:
        lines = [f"{i['from']}: {i['summary']}" for i in rest[:5]]
        more = f" 외 {len(rest) - 5}통" if len(rest) > 5 else ""
        say = f"중요한 메일이 {len(rest)}통 왔어요. " + " ".join(f"{l}." for l in lines[:2]) + more
        notify.deliver("📧 중요 메일", "\n".join("• " + l for l in lines) + more if quiet else say,
                       voice=not quiet, background=True)


def register() -> None:
    def handler(mail: dict) -> None:
        on_mail(mail)
    mailwatch.register("mailbrain", handler)
    if flush_alerts not in mailwatch.after_scan:
        mailwatch.after_scan.append(flush_alerts)
    if not _load_state().get("backfill_done"):
        def later():
            time.sleep(300)  # 첫 메일 훑기가 끝난 뒤
            try:
                backfill_payments()
            except Exception:
                log.exception("payment backfill failed")
        threading.Thread(target=later, daemon=True, name="pay-backfill").start()


# ── 처음 한 번: 지난 90일 결제 메일로 가계부 채우기 ───────────────
def backfill_payments(days: int = 90, limit: int = 400) -> dict:
    st = _load_state()
    if st.get("backfill_done"):
        return {"skipped": True}
    from .tools import google
    if google.load_credentials() is None or not local_llm.available():
        return {"error": "not ready"}
    gm = google._service("gmail", "v1")
    q = (f"newer_than:{days}d -in:spam -in:trash (결제 OR 승인 OR 영수증 OR 주문 OR 청구 OR 구독 OR 환불 "
         f"OR receipt OR invoice OR payment OR subscription)")
    ids, page = [], None
    while len(ids) < limit:
        r = gm.users().messages().list(userId="me", q=q, maxResults=100, pageToken=page).execute()
        ids += [m["id"] for m in r.get("messages", [])]
        page = r.get("nextPageToken")
        if not page:
            break
    have = {r["id"] for r in _rows(LEDGER)}
    n = 0
    for mid in ids[:limit]:
        if mid in have:
            continue
        try:
            mail = mailwatch._fetch(gm, mid)
            c = classify(mail)
            if c["payment"]:
                _add_payment(mail, c["payment"])
                n += 1
        except Exception as e:
            log.info("backfill %s: %s", mid, str(e)[:120])
    st["backfill_done"] = time.time()
    _save_state(st)
    log.info("payment backfill: %d mails checked, %d payments", len(ids), n)
    return {"checked": len(ids), "payments": n}


# ── 조회 (도구에서 씀) ───────────────────────────────────────────
def _period(period: str) -> tuple[float, str]:
    now = datetime.now()
    if period in ("today", "오늘"):
        start, label = now.replace(hour=0, minute=0, second=0, microsecond=0), "오늘"
    elif period in ("week", "이번 주", "this_week"):
        start, label = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0), "이번 주"
    elif period in ("last_month", "지난달"):
        first = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        start = (first - timedelta(days=1)).replace(day=1)
        return start.timestamp(), "지난달"
    elif period.endswith("d") and period[:-1].isdigit():
        start, label = now - timedelta(days=int(period[:-1])), f"최근 {period[:-1]}일"
    else:
        start, label = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0), "이번 달"
    return start.timestamp(), label


ALIASES = {"우아한형": "배달의민족", "배민": "배달의민족", "구글": "Google", "코리아세븐": "세븐일레븐", "씨유": "CU", "비지에프리테일": "CU", "지에스리테일": "GS25",
           "쿠팡": "쿠팡", "anthropic": "Anthropic (Claude)", "kt": "KT", "케이티": "KT", "apple": "Apple", "google": "Google"}


def canon(m: str) -> str:
    """같은 가게의 다른 표기 합치기: ㈜우아한형제들 / 주식회사우아한형 → 배달의민족"""
    x = re.sub(r"\(주\)|㈜|주식회사|\(유\)|유한회사|,?\s*(inc|pbc|ltd|llc|corp)\.?", "", m, flags=re.I).strip(" ,.")
    low = x.lower().replace(" ", "")
    if re.fullmatch(r"(삼성|신한|국민|kb|현대|롯데|우리|하나|bc|비씨|nh|농협|ibk)(카드)?\d*", low):
        return "(가맹점 미상)"  # 카드 이름만 잡힌 경우
    for k, v in ALIASES.items():
        if low.startswith(k):
            return v
    return x or m


RECEIPT = re.compile(r"영수증|receipt", re.I)


def clean_rows() -> list[dict]:
    """가계부에서 같은 결제가 두 번 적힌 것을 합친다 (파일은 그대로 두고 읽을 때만).
    - 메일과 문자로 각각 온 같은 결제: 금액·상태가 같고 10분 안, 출처가 다름
    - 요금 청구서 안내 + 실제 카드 결제: 통신·보험처럼 매달 내는 곳은 같은 금액이 7일 안에 두 번이면 한 번"""
    from .subs import BILL
    out: list[dict] = []
    for r in sorted(_rows(LEDGER), key=lambda r: r["ts"]):
        if r["status"] == "예정" and RECEIPT.search(r.get("subject", "")):
            r["status"] = "승인"  # 영수증인데 '예정'으로 잘못 읽은 것
        m, src, dup = canon(r["merchant"]), r.get("source", "메일"), None
        for o in reversed(out):
            gap = r["ts"] - o["ts"]
            if gap > 7 * 86400:
                break
            if o["amount"] != r["amount"] or o["status"] != r["status"] or not r["amount"]:
                continue
            same = canon(o["merchant"]) == m
            if (gap < 600 and src != o.get("source", "메일")) or (same and BILL.search(m)):
                dup = o
                break
        if dup is None:
            out.append(r)
        elif BILL.search(m):  # 나중 것이 실제 결제
            out.remove(dup)
            out.append(r)
        elif canon(dup["merchant"]).startswith("(") and not m.startswith("("):
            dup["merchant"] = r["merchant"]
    return out


def spending(period: str = "month", merchant: str = "") -> dict:
    start, label = _period(period)
    end = time.time()
    if label == "지난달":
        end = datetime.now().replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()
    merchant = canon(merchant) if merchant else ""
    rows = [r for r in clean_rows() if start <= r["ts"] < end and (not merchant or merchant.lower() in (r["merchant"] + canon(r["merchant"])).lower())]
    by = defaultdict(int)
    total = 0
    for r in rows:
        sign = -1 if r["status"] in ("취소", "환불") else (0 if r["status"] in ("실패", "예정", "이체") else 1)
        by[canon(r["merchant"])] += sign * r["amount"]
        total += sign * r["amount"]
    top = sorted(((m, a) for m, a in by.items() if a), key=lambda x: -x[1])[:10]
    return {"period": label, "total_krw": total, "count": len(rows),
            "by_merchant": [{"merchant": m, "amount": a} for m, a in top],
            "failed": [{"merchant": r["merchant"], "amount": r["amount"], "when": datetime.fromtimestamp(r["ts"]).strftime("%m/%d")}
                       for r in rows if r["status"] == "실패"],
            "recent": [{"when": datetime.fromtimestamp(r["ts"]).strftime("%m/%d %H:%M"), "merchant": canon(r["merchant"]),
                        "amount": r["amount"], "status": r["status"]} for r in sorted(rows, key=lambda r: -r["ts"])[:8]],
            "sources": dict(sorted(defaultdict(int, {k: sum(1 for r in rows if r.get("source", "메일") == k)
                                                    for k in {r.get("source", "메일") for r in rows}}).items())),
            "note": "메일·휴대폰 카드 문자·금융 앱 알림으로 온 결제를 합친 것 (현금·알림 없는 결제는 빠짐). 이체는 합계에서 뺌"}


def subscriptions() -> dict:
    from . import subs
    return subs.summary()


def digest(hours: int = 24, only_important: bool = True) -> dict:
    since = time.time() - hours * 3600
    rows = [r for r in _rows(DIGEST) if r["ts"] >= since]
    cats = defaultdict(int)
    for r in rows:
        cats[r["category"]] += 1
    pick = [r for r in rows if r["important"]] if only_important else rows
    return {"hours": hours, "total": len(rows), "by_category": dict(cats),
            "mails": [{"when": datetime.fromtimestamp(r["ts"]).strftime("%m/%d %H:%M"), "from": r["from"],
                       "summary": r["summary"], "category": r["category"], "id": r["id"]}
                      for r in sorted(pick, key=lambda r: -r["ts"])[:15]]}


def morning_line() -> str:
    d = digest(16, True)
    if not d["total"]:
        return ""
    imp = d["mails"]
    if not imp:
        return f"밤사이 메일 {d['total']}통은 광고나 알림뿐이에요."
    first = imp[-1] if len(imp) == 1 else imp[0]
    return f"밤사이 메일 {d['total']}통 중 중요한 건 {len(imp)}통이에요. {first['from']}: {first['summary']}."
