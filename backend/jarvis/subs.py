"""정기 결제 찾기: 가계부에서 '같은 곳 · 비슷한 금액 · 한 달 간격'으로 이어지는 결제를 골라낸다.

가게 단위가 아니라 결제 줄기(chain) 단위라서, 한 곳에서 여러 요금이 나가도(KT 휴대폰·인터넷) 따로 잡고
자주 가는 편의점·배달은 우연히 한 달 간격이 맞아도 넣지 않는다.
가격이 오르면, 무료 체험이 끝난다는 메일이 오면 한 번 알린다. 상태: data/subs.json
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections import defaultdict
from datetime import datetime

from . import mailwatch, notify
from .config import DATA_DIR

log = logging.getLogger("jarvis.subs")
STATE = DATA_DIR / "subs.json"
DAY = 86400

BILL = re.compile(r"^KT$|SKT|SK텔레콤|LG ?U|유플러스|알뜰폰|보험|생명|화재|도시가스|한국전력|전기요금|수도|관리비|렌탈|코웨이", re.I)
SHOP = re.compile(r"^CU$|^GS25|세븐일레븐|이마트24|미니스톱|편의점|배달의민족|요기요|쿠팡이츠|전자담배|택시|약국|카페|커피|식당|PC|가맹점 미상", re.I)
KNOWN = re.compile(r"anthropic|claude|openai|chatgpt|netflix|넷플릭스|youtube|유튜브|spotify|apple|icloud|google|vercel|github|notion|figma|"
                   r"cursor|adobe|microsoft|dropbox|티빙|웨이브|왓챠|disney|디즈니|멜론|지니|벅스|밀리|리디|한컴|leetcode|네이버플러스|midjourney", re.I)
CANCEL = {
    "anthropic": "claude.ai › 설정 › 결제", "google": "play.google.com/store/account/subscriptions", "youtube": "youtube.com/paid_memberships",
    "apple": "아이폰·Mac 설정 › Apple 계정 › 구독", "vercel": "vercel.com › Settings › Billing", "쿠팡": "쿠팡 앱 › 마이쿠팡 › 와우 멤버십",
    "netflix": "netflix.com/account", "한컴": "한컴 계정 › 결제 관리", "openai": "chatgpt.com › 설정 › 구독", "github": "github.com/settings/billing",
}
TRIAL = re.compile(r"(무료\s*)?체험.{0,20}(종료|만료|끝|마감)|유료.{0,10}(전환|결제).{0,10}(예정|됩니다)|(free )?trial.{0,40}(end|expir|about to)", re.I)


def _load() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def _save(d: dict) -> None:
    STATE.write_text(json.dumps(d, ensure_ascii=False))
    STATE.chmod(0o600)


def _name(merchant: str, r: dict) -> str:
    if merchant == "쿠팡" and "멤버십" in r.get("subject", ""):
        return "쿠팡 와우 멤버십"
    return merchant


def _chains(rows: list[dict], exact: bool) -> list[list[dict]]:
    """26~35일 간격으로 이어지는 결제 줄기. 금액은 25% 안(자주 쓰는 곳은 똑같아야)."""
    chains: list[list[dict]] = []
    for r in sorted(rows, key=lambda r: r["ts"]):
        best = None
        for c in chains:
            gap, prev = (r["ts"] - c[-1]["ts"]) / DAY, c[-1]["amount"]
            diff = abs(r["amount"] - prev) / prev
            if 26 <= gap <= 35 and (diff == 0 if exact else diff <= 0.25) and (best is None or diff < best[0]):
                best = (diff, c)
        if best:
            best[1].append(r)
        else:
            chains.append([r])
    return chains


def find() -> dict:
    from . import mailbrain
    now = time.time()
    by: dict[str, list[dict]] = defaultdict(list)
    failed = []
    for r in mailbrain.clean_rows():
        m = mailbrain.canon(r["merchant"])
        if r["status"] == "승인" and r["amount"] > 0:
            by[_name(m, r)].append(r)
        elif r["status"] == "실패" and KNOWN.search(m) and now - r["ts"] < 35 * DAY:
            failed.append({"name": m, "amount": r["amount"], "when": _d(r["ts"])})
    out = []
    for m, rows in by.items():
        if SHOP.search(m):
            continue
        busy = len(rows) >= 6 and not KNOWN.search(m) and not BILL.search(m)
        for c in _chains(rows, exact=busy):
            sure = len(c) >= (3 if busy else 2)
            if not sure and not KNOWN.search(m):
                continue
            last = c[-1]
            if now - last["ts"] > 40 * DAY:  # 한 달 넘게 안 나감 = 끝난 구독
                continue
            prev = c[-2]["amount"] if len(c) > 1 else None
            kind = "고정 요금" if BILL.search(m) else ("정기 구매 추정" if busy else "구독")
            item = {"name": m, "kind": kind, "monthly_krw": last["amount"], "last": _d(last["ts"]),
                    "next_expected": _d(last["ts"] + 30.4 * DAY), "times_seen": len(c), "certain": sure,
                    "_ts": last["ts"], "_key": f"{m}|{int(last['ts'])}"}
            if prev and last["amount"] > prev * (1.1 if kind == "고정 요금" else 1.02):
                item["price_up_from"] = prev
            how = next((v for k, v in CANCEL.items() if k in m.lower()), None)
            if how and kind == "구독":
                item["cancel_at"] = how
            out.append(item)
    out.sort(key=lambda s: (s["kind"] != "구독", -s["monthly_krw"]))
    return {"items": out, "failed": failed}


def _d(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def summary() -> dict:
    f = find()
    items = [{k: v for k, v in i.items() if not k.startswith("_")} for i in f["items"]]
    tot = defaultdict(int)
    for i in items:
        tot[i["kind"]] += i["monthly_krw"]
    review = [{"name": i["name"], "why": f"{i['price_up_from']:,}원에서 {i['monthly_krw']:,}원으로 오름"} for i in items if i.get("price_up_from")]
    review += [{"name": x["name"], "why": f"{x['when']} {x['amount']:,}원 결제 실패: 안 쓰면 그대로 두고, 쓰면 카드 확인"} for x in f["failed"]]
    return {"items": items, "monthly_total_krw": dict(tot), "subscriptions_yearly_krw": tot.get("구독", 0) * 12, "worth_reviewing": review,
            "note": "certain=false 는 아직 한 번만 결제돼 구독으로 추정한 것. 실제로 쓰는지는 알 수 없으니 해지 후보는 주인에게 물어볼 것. "
                    "해지는 주인이 직접 (cancel_at 안내). 메일·문자로 오지 않은 결제는 빠짐."}


# ── 알림 ────────────────────────────────────────────────────────
def check_price_up() -> None:
    """메일을 훑은 뒤마다: 새로 오른 요금이 있으면 한 번 알린다."""
    from . import mailbrain
    d = _load()
    told = d.setdefault("price_told", [])
    for i in find()["items"]:
        if i.get("price_up_from") and i["_key"] not in told and time.time() - i["_ts"] < 2 * DAY:
            told.append(i["_key"])
            _save(d)
            notify.deliver("💳 구독료 인상", f"{i['name']} 요금이 {i['price_up_from']:,}원에서 {i['monthly_krw']:,}원으로 올랐어요.",
                           voice=not mailbrain._quiet_now(), background=True)


def on_mail(mail: dict) -> None:
    """무료 체험이 곧 끝난다는 메일 (광고 메일은 제외)."""
    from . import mailbrain
    if time.time() - mail["date_ts"] > mailbrain.ALERT_WINDOW_S or "CATEGORY_PROMOTIONS" in mail.get("labels", []):
        return
    if TRIAL.search(mail["subject"]):
        who = mailbrain._sender(mail["from"])
        notify.deliver("⏰ 무료 체험 종료 안내", f"{who}에서 무료 체험이 곧 끝난다고 메일이 왔어요. 안 쓰시면 끝나기 전에 해지하세요. 제목: {mail['subject'][:60]}",
                       voice=not mailbrain._quiet_now(), background=True)


def register() -> None:
    mailwatch.register("subs", on_mail)
    if check_price_up not in mailwatch.after_scan:
        mailwatch.after_scan.append(check_price_up)
