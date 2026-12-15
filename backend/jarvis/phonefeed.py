"""휴대폰 문자·알림 → 자비스 (무선 디버깅 adb로 읽기, 휴대폰에 앱 설치 없음).

- 문자: 문자함(content://sms/inbox)에서 마지막으로 본 번호 이후의 새 문자만 읽는다.
  문자는 휴대폰에 남아 있으므로, 밖에 있어 연결이 끊긴 동안 온 문자도 다시 연결되면 따라잡는다.
- 알림: 지금 떠 있는 금융 앱 알림(토스·카드 앱 등)을 1분마다 훑는다 (알림은 지우면 사라지므로 연결 중일 때만).
- 카드 승인·취소·거절 문자/알림 → 가계부(ledger.jsonl, mailbrain 과 같은 장부). 거절은 바로 알림.
- 택배 운송장 문자 → parcels_found.jsonl (택배 조회 기능이 씀).
- 인증번호 문자는 읽자마자 버린다 (저장·전달·AI 입력 모두 안 함). 문자 원문도 저장하지 않고 뽑은 항목만 남긴다.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time

from . import local_llm, loginwatch, mailbrain, notify
from .config import DATA_DIR

log = logging.getLogger("jarvis.phonefeed")

STATE = DATA_DIR / "phonefeed.json"
BACKFILL_DAYS = 90
ALERT_WINDOW_S = 45 * 60
_busy = threading.Lock()

OTP = re.compile(r"인증\s*번호|인증\s*코드|verification|\bOTP\b|보안\s*코드|확인\s*코드|일회용\s*비밀번호", re.I)
AMOUNT = re.compile(r"(?<![\d.])(\d{1,3}(?:,\d{3})+|\d+)\s*원")
PAYISH = re.compile(r"승인|결제|사용|일시불|할부|체크|취소|거절|한도\s*초과|잔액\s*부족|자동\s*이체|출금|이용")
DECLINE = re.compile(r"거절|한도\s*초과|잔액\s*부족|승인\s*실패|결제\s*실패|사용\s*불가")
CANCEL = re.compile(r"승인\s*취소|결제\s*취소|취소\s*승인|매출\s*취소")
STATEMENT = re.compile(r"결제\s*예정|청구\s*금액|명세서|이용\s*대금|결제\s*일|출금\s*예정|납부\s*예정|결제\s*금액\s*안내|이번\s*달\s*결제")
TRANSFER = re.compile(r"출금|자동\s*이체|이체")
INCOME = re.compile(r"입금")
PARCEL = re.compile(r"운송장|송장\s*번호|배송\s*(시작|출발|중)|택배|발송\s*(완료|되었)")
FIN_PKGS = re.compile(r"toss|kakaopay|kakaobank|card|spay|naverfin|payco|bank|ionebank|smartbank|wooricard|hanaskcard|"
                      r"shcard|kbcard|lottecard|samsungcard|hyundaicard|bccard|nhcard|kbstar|shinhan|hana", re.I)


def _load() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def _save(d: dict) -> None:
    d["notif_seen"] = d.get("notif_seen", [])[-600:]
    STATE.write_text(json.dumps(d))
    STATE.chmod(0o600)


def _android():
    from .tools import android
    return android


# ── 결제 한 건 뽑기 ─────────────────────────────────────────────
PAY_EXAMPLE = {"merchant": "<결제한 곳(가맹점)>", "amount": 0, "status": "<승인|취소|실패|이체>", "method": "<카드사·카드 이름>"}
PAY_INSTRUCTION = ("카드·은행 결제 알림 문자 하나에서 결제 정보를 JSON으로 뽑아. merchant는 돈을 쓴 가맹점 이름 "
                   "(카드사 이름이나 받는 사람 이름이 아님. 모르면 빈칸). amount는 결제 금액 숫자(원), 누적·잔액·한도 금액이 아님. "
                   "status: 승인, 취소, 실패(거절·한도초과·잔액부족), 이체(계좌 출금·자동이체). 결제 알림이 아니면 amount 0.")


def parse_payment(text: str) -> dict | None:
    if OTP.search(text) or INCOME.search(text) and not PAYISH.search(text.replace("입금", "")):
        return None
    if not (AMOUNT.search(text) and PAYISH.search(text)):
        return None
    r = local_llm.extract(PAY_INSTRUCTION, text, PAY_EXAMPLE, timeout=90)
    try:
        amount = int(float(str(r.get("amount", 0)).replace(",", "") or 0))
    except (ValueError, AttributeError):
        amount = 0
    if amount <= 0:
        m = AMOUNT.search(text)
        amount = int(m.group(1).replace(",", "")) if m else 0
    status = r.get("status") if r.get("status") in ("승인", "취소", "실패", "이체") else None
    if STATEMENT.search(text):
        status = "예정"   # 카드 대금·명세서 안내: 개별 결제가 아니므로 합계에서 뺀다
    elif DECLINE.search(text):
        status = "실패"
    elif CANCEL.search(text):
        status = "취소"
    elif not status:
        status = "이체" if TRANSFER.search(text) else "승인"
    merchant = str(r.get("merchant") or "").strip()
    if merchant.startswith("<"):
        merchant = ""
    method = str(r.get("method") or "").strip()
    if method.startswith("<"):
        method = ""
    if not method:
        m = re.search(r"([가-힣A-Za-z]{2,8}(?:카드|페이|Pay|뱅크|은행))", text)
        method = m.group(1) if m else ""
    if amount <= 0:
        return None
    if re.fullmatch(r"[가-힣A-Za-z]{1,6}카드", merchant.replace(" ", "")) and status == "승인":
        status = "예정"  # 가맹점이 카드사 자신 = 카드 대금 청구 안내
    return {"merchant": merchant[:40] or "(가맹점 미상)", "amount": amount, "status": status, "method": method[:30]}


def _dup(ts: float, p: dict) -> bool:
    """같은 결제가 문자·앱 알림·메일로 여러 번 오는 것 합치기 (같은 금액·상태, 10분 안)."""
    for r in mailbrain._rows(mailbrain.LEDGER)[-300:]:
        if r["amount"] == p["amount"] and r["status"] == p["status"] and abs(r["ts"] - ts) < 600:
            return True
    return False


def _record(rid: str, ts: float, p: dict, source: str) -> bool:
    if any(r["id"] == rid for r in mailbrain._rows(mailbrain.LEDGER)[-2000:]) or _dup(ts, p):
        return False
    mailbrain._append(mailbrain.LEDGER, {"id": rid, "ts": ts, "merchant": p["merchant"], "amount": p["amount"],
                                         "currency": "KRW", "status": p["status"], "method": p["method"], "source": source})
    if p["status"] == "실패" and time.time() - ts < ALERT_WINDOW_S:
        quiet = mailbrain._quiet_now()
        notify.deliver("⚠️ 결제 거절", f"{p['method'] or '카드'} 결제가 거절됐어요. {p['merchant']} {p['amount']:,}원. "
                       "한도나 잔액을 확인해 주세요.", voice=not quiet, background=True)
    return True


def _parcel(rid: str, ts: float, text: str) -> None:
    if OTP.search(text) or not PARCEL.search(text):
        return
    m = re.search(r"(?:운송장|송장)\s*(?:번호)?\s*[:：]?\s*([\d-]{9,16})", text) or re.search(r"\b(\d{10,14})\b", text)
    if not m:
        return
    inv = re.sub(r"\D", "", m.group(1))
    carrier = (re.search(r"(CJ\s*대한통운|대한통운|롯데택배|한진택배|우체국|로젠택배|경동택배|쿠팡|CU\s*편의점택배|GS\s*Postbox|"
                         r"일양로지스|합동택배|대신택배|천일택배)", text) or [None, ""])[1]
    path = DATA_DIR / "parcels_found.jsonl"
    if path.exists() and inv in path.read_text():
        return
    mailbrain._append(path, {"id": rid, "ts": ts, "carrier": carrier, "invoice": inv, "from": "문자", "subject": ""})


# ── 문자 ────────────────────────────────────────────────────────
ROW = re.compile(r"_id=(\d+), address=(.*?), date=(\d+), body=(.*)", re.S)


def _sms_rows(where: str) -> list[tuple[int, str, float, str]]:
    out = _android()._sh(f"content query --uri content://sms/inbox --projection _id:address:date:body "
                         f"--where \"{where}\" --sort '_id ASC'", 120)
    rows = []
    for chunk in re.split(r"(?:^|\n)Row: \d+ ", out):
        m = ROW.match(chunk.strip())
        if m:
            rows.append((int(m.group(1)), m.group(2), int(m.group(3)) / 1000, m.group(4).strip()))
    return rows


def _handle_sms(rows) -> int:
    n = 0
    for sid, _addr, ts, body in rows:
        if OTP.search(body):
            continue  # 인증번호: 버림
        loginwatch.on_text(f"sms:{sid}", ts, body, "문자")
        p = parse_payment(body)
        if p and _record(f"sms:{sid}", ts, p, "문자"):
            n += 1
        _parcel(f"sms:{sid}", ts, body)
    return n


def poll_sms(d: dict) -> int:
    last = d.get("sms_last")
    if last is None:  # 처음: 지금까지 번호만 기억하고, 지난 90일치는 백그라운드로 채운다
        top = _android()._sh("content query --uri content://sms/inbox --projection _id --sort '_id DESC LIMIT 1'")
        m = re.search(r"_id=(\d+)", top)
        d["sms_last"] = int(m.group(1)) if m else 0
        threading.Thread(target=backfill_sms, args=(d["sms_last"],), daemon=True, name="sms-backfill").start()
        return 0
    rows = _sms_rows(f"_id>{int(last)}")
    if rows:
        d["sms_last"] = max(r[0] for r in rows)
    return _handle_sms(rows)


def backfill_sms(upto: int) -> None:
    since = int((time.time() - BACKFILL_DAYS * 86400) * 1000)
    try:
        rows = _sms_rows(f"date>{since} AND _id<={upto}")
        cands = [r for r in rows if not OTP.search(r[3]) and (PAYISH.search(r[3]) and AMOUNT.search(r[3]) or PARCEL.search(r[3]))]
        n = _handle_sms(cands)
        d = _load()
        d["backfill_done"] = time.time()
        _save(d)
        log.info("sms backfill: %d sms, %d candidates, %d payments", len(rows), len(cands), n)
    except Exception:
        log.exception("sms backfill failed")


# ── 채팅+(RCS) 메시지: 삼성 메시지에서 카드사 안내가 이쪽에 저장되는 경우가 많다 ─────────────
def _chat_rows(where: str) -> list[tuple[int, str, float, str]]:
    out = _android()._sh(f"content query --uri content://im/chat --projection _id:address:date:body "
                         f"--where \"type=1 AND {where}\" --sort '_id ASC'", 120)
    rows = []
    for chunk in re.split(r"(?:^|\n)Row: \d+ ", out):
        m = ROW.match(chunk.strip())
        if m:
            rows.append((int(m.group(1)), m.group(2), int(m.group(3)) / 1000, m.group(4).strip()))
    return rows


def poll_chat(d: dict) -> int:
    last = d.get("chat_last")
    if last is None:
        top = _android()._sh("content query --uri content://im/chat --projection _id --sort '_id DESC LIMIT 1'")
        m = re.search(r"_id=(\d+)", top)
        if not m:
            return 0  # 채팅+ 메시지함이 없는 휴대폰
        d["chat_last"] = int(m.group(1))
        threading.Thread(target=backfill_chat, args=(d["chat_last"],), daemon=True, name="chat-backfill").start()
        return 0
    rows = _chat_rows(f"_id>{int(last)}")
    if rows:
        d["chat_last"] = max(r[0] for r in rows)
    return _handle_sms([(f"c{r[0]}", *r[1:]) for r in rows])


def backfill_chat(upto: int) -> None:
    since = int((time.time() - BACKFILL_DAYS * 86400) * 1000)
    try:
        rows = _chat_rows(f"date>{since} AND _id<={upto}")
        cands = [r for r in rows if not OTP.search(r[3]) and (PAYISH.search(r[3]) and AMOUNT.search(r[3]) or PARCEL.search(r[3]))]
        n = _handle_sms([(f"c{r[0]}", *r[1:]) for r in cands])
        log.info("chat backfill: %d msgs, %d candidates, %d payments", len(rows), len(cands), n)
    except Exception:
        log.exception("chat backfill failed")


# ── 장문 문자(LMS/MMS): 카드 승인 안내는 대부분 이쪽으로 온다 ─────────────
def _mms_rows(where: str) -> list[tuple[int, str, float, str]]:
    a = _android()
    heads = a._sh(f"content query --uri content://mms --projection _id:date --where \"msg_box=1 AND {where}\" --sort '_id ASC'", 120)
    meta = {int(m.group(1)): int(m.group(2)) for m in re.finditer(r"_id=(\d+), date=(\d+)", heads)}
    if not meta:
        return []
    rows = []
    ids = sorted(meta)
    for i in range(0, len(ids), 80):
        chunk = ids[i:i + 80]
        out = a._sh(f"content query --uri content://mms/part --projection mid:text "
                    f"--where \"ct='text/plain' AND mid IN ({','.join(map(str, chunk))})\"", 120)
        for part in re.split(r"(?:^|\n)Row: \d+ ", out):
            m = re.match(r"mid=(\d+), text=(.*)", part.strip(), re.S)
            if m and int(m.group(1)) in meta:
                rows.append((int(m.group(1)), "", float(meta[int(m.group(1))]), m.group(2).strip()))
    return rows


def poll_mms(d: dict) -> int:
    last = d.get("mms_last")
    if last is None:
        top = _android()._sh("content query --uri content://mms --projection _id --sort '_id DESC LIMIT 1'")
        m = re.search(r"_id=(\d+)", top)
        d["mms_last"] = int(m.group(1)) if m else 0
        threading.Thread(target=backfill_mms, args=(d["mms_last"],), daemon=True, name="mms-backfill").start()
        return 0
    rows = _mms_rows(f"_id>{int(last)}")
    if rows:
        d["mms_last"] = max(r[0] for r in rows)
    return _handle_sms([(f"m{r[0]}", *r[1:]) for r in rows])


def backfill_mms(upto: int) -> None:
    since = int(time.time() - BACKFILL_DAYS * 86400)  # mms date 는 초 단위
    try:
        rows = _mms_rows(f"date>{since} AND _id<={upto}")
        cands = [r for r in rows if not OTP.search(r[3]) and (PAYISH.search(r[3]) and AMOUNT.search(r[3]) or PARCEL.search(r[3]))]
        n = _handle_sms([(f"m{r[0]}", *r[1:]) for r in cands])
        log.info("mms backfill: %d mms, %d candidates, %d payments", len(rows), len(cands), n)
    except Exception:
        log.exception("mms backfill failed")


# ── 금융 앱 알림 ─────────────────────────────────────────────────
KAKAO_FIN = re.compile(r"^(?:[A-Za-z가-힣]{0,6})(카드|은행|뱅크|페이|Pay|증권|캐피탈|저축은행)\b|토스|카카오페이|네이버페이|삼성페이|"
                       r"신한|국민|KB|우리|하나|농협|NH|현대카드|삼성카드|롯데카드|BC|비씨|IBK|기업은행|케이뱅크|카카오뱅크", re.I)
# 로그인 경고를 앱 알림으로 보내는 곳 (그 밖의 앱 알림은 보지 않음)
LOGIN_PKGS = re.compile(r"^com\.google\.android\.gms$|^com\.nhn\.android\.(search|naveraccount)|^com\.github\.android$|^com\.microsoft\.|"
                        r"^com\.discord$|^com\.instagram\.android$|^com\.facebook\.katana$|^viva\.republica\.toss$|^com\.valvesoftware\.")
LOGIN_CH = re.compile(r"^(카카오계정|카카오|네이버|네이버 ?알림|토스|쿠팡)$")
NREC = re.compile(r"NotificationRecord\(0x[0-9a-f]+: pkg=(\S+)")


def poll_notifications(d: dict) -> int:
    out = _android()._sh("dumpsys notification --noredact | grep -E 'NotificationRecord\\(|android\\.(title|text|bigText)=| when = '", 60)
    seen = set(d.get("notif_seen", []))
    n = 0
    cur: dict = {}

    def flush():
        nonlocal n
        pkg = cur.get("pkg", "")
        if not pkg or "messaging" in pkg:
            return
        if LOGIN_PKGS.search(pkg) or pkg == "com.kakao.talk" and LOGIN_CH.search(cur.get("title") or ""):
            t = " ".join(x for x in (cur.get("title"), cur.get("bigText") or cur.get("text")) if x)
            if t and not OTP.search(t):
                k = hashlib.sha1(f"{pkg}|{cur.get('when')}|{t}".encode()).hexdigest()[:16]
                loginwatch.on_text(f"noti:{k}", cur.get("when") or time.time(), t, "휴대폰 알림", trusted_app=True)
        if pkg == "com.kakao.talk":  # 카카오 알림톡: 카드·은행·페이 채널만 (개인 대화는 보지 않음)
            if not KAKAO_FIN.search(cur.get("title") or ""):
                return
        elif not FIN_PKGS.search(pkg):
            return
        text = " ".join(x for x in (cur.get("title"), cur.get("bigText") or cur.get("text")) if x)
        if not text or OTP.search(text):
            return
        key = hashlib.sha1(f"{pkg}|{cur.get('when')}|{text}".encode()).hexdigest()[:16]
        if key in seen:
            return
        seen.add(key)
        d.setdefault("notif_seen", []).append(key)
        p = parse_payment(text)
        if p and _record(f"noti:{key}", cur.get("when") or time.time(), p, "앱 알림"):
            n += 1

    for line in out.splitlines():
        m = NREC.search(line)
        if m:
            flush()
            cur = {"pkg": m.group(1)}
            continue
        m = re.search(r"android\.(title|text|bigText)=(?:String|SpannableString) \((.*)\)\s*$", line)
        if m:
            cur[m.group(1)] = m.group(2)
            continue
        m = re.search(r" when = (\d{12,})", line)
        if m:
            cur["when"] = int(m.group(1)) / 1000
    flush()
    return n


# ── 1분마다 (server 루프) ────────────────────────────────────────
def poll() -> dict:
    if not _busy.acquire(blocking=False):
        return {"busy": True}
    try:
        a = _android()
        if not a._load().get("serial") or not a._serial():
            return {"connected": False}
        d = _load()
        got = {"sms": poll_sms(d), "lms": poll_mms(d), "chat": poll_chat(d), "notifications": poll_notifications(d)}
        d["last_ok"] = time.time()
        _save(d)
        if any(got.values()):
            log.info("phonefeed: %s", got)
        return {"connected": True, **got}
    except Exception as e:
        log.info("phonefeed poll failed: %s", str(e)[:200])
        return {"error": str(e)[:200]}
    finally:
        _busy.release()


def status() -> dict:
    d = _load()
    last = d.get("last_ok")
    return {"last_read": time.strftime("%m/%d %H:%M", time.localtime(last)) if last else None,
            "sms_backfill_done": bool(d.get("backfill_done"))}
