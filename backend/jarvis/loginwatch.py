"""계정 침입 신호: 낯선 로그인·비밀번호 변경·복구 정보 변경 안내를 메일과 휴대폰 문자·알림에서 잡아 바로 알린다.

- AI 를 쓰지 않고 규칙으로만 본다 (빠르고, 메일 속 지시에 속지 않음). 인증번호 문자는 보지 않는다.
- 보낸 주소가 그 서비스의 진짜 도메인인지 확인한다. 아니면 '피싱 의심'으로 알린다.
- 알림에는 항상 "메일 속 링크 말고 앱에서 직접 확인"을 붙인다.
기록: data/login_alerts.jsonl + 보안 이벤트
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime

from . import guard, mailwatch, notify
from .config import DATA_DIR

log = logging.getLogger("jarvis.loginwatch")
LOG = DATA_DIR / "login_alerts.jsonl"
ALERT_WINDOW_S = 60 * 60

SERVICES = {
    "google.com": "Google", "naver.com": "네이버", "navercorp.com": "네이버", "kakao.com": "카카오", "kakaocorp.com": "카카오",
    "apple.com": "Apple", "microsoft.com": "Microsoft", "github.com": "GitHub", "gitlab.com": "GitLab", "facebookmail.com": "Facebook",
    "instagram.com": "Instagram", "x.com": "X", "twitter.com": "X", "discord.com": "Discord", "spotify.com": "Spotify", "amazon.com": "Amazon",
    "amazonaws.com": "AWS", "netflix.com": "Netflix", "coupang.com": "쿠팡", "toss.im": "토스", "steampowered.com": "Steam", "nexon.com": "넥슨",
    "openai.com": "OpenAI", "anthropic.com": "Anthropic", "claude.com": "Claude", "vercel.com": "Vercel", "slack.com": "Slack", "notion.so": "Notion",
    "linkedin.com": "LinkedIn", "paypal.com": "PayPal", "tailscale.com": "Tailscale", "docker.com": "Docker", "cloudflare.com": "Cloudflare",
    "telegram.org": "텔레그램", "samsung.com": "삼성", "atlassian.com": "Atlassian", "dropbox.com": "Dropbox", "tossbank.com": "토스뱅크",
}
CHANGED = re.compile(r"비밀번호.{0,8}(변경|재설정)(되었|됐|했|하였|완료| 안내| 알림)|(2단계|이중)\s*인증.{0,10}(해제|꺼|사용 중지)|복구.{0,12}(변경|추가|삭제)|"
                     r"password (was|has been|is) ?(successfully )?(changed|reset|updated)|your password.{0,12}changed|(two-?factor|2-?step).{0,25}(disabled|turned off|removed)|"
                     r"recovery (email|phone).{0,20}(changed|added|removed)|(ssh key|personal access token|deploy key).{0,30}(added|created)|(third-party|oauth).{0,40}(added|authorized|granted)|(앱|애플리케이션).{0,12}(액세스|접근).{0,6}(허용|부여)", re.I)
LOGIN = re.compile(r"(새로운|새|낯선|다른|해외|등록되지 않은|알 수 없는)\s*(기기|환경|위치|브라우저|장소|지역|국가|IP).{0,14}(로그인|접속)|새로운\s*로그인|해외.{0,6}로그인|"
                   r"로그인.{0,6}(알림|시도|차단|감지)|의심스러운.{0,10}(로그인|활동|접속)|비정상.{0,8}(로그인|접근|접속)|"
                   r"new (sign-?in|log-?in|device)|(sign-?in|log-?in) (from|attempt|alert|detected|notification)|(suspicious|unusual).{0,20}(sign|log|activity|access)", re.I)
GENERIC = re.compile(r"^(보안 알림|security alert)\b", re.I)  # Google: 제목은 이것뿐, 내용은 본문에
AD = re.compile(r"이벤트|할인|쿠폰|혜택|\(광고\)|% ?off|sale|webinar", re.I)


def _service(frm: str) -> tuple[str, bool]:
    """(서비스 이름, 진짜 도메인인지)"""
    m = re.search(r"@([\w.\-]+)>?\s*$", frm.strip())
    dom = m.group(1).lower().strip(".") if m else ""
    for d, name in SERVICES.items():
        if dom == d or dom.endswith("." + d):
            return name, True
    disp = (re.match(r'\s*"?([^"<@]+?)"?\s*<', frm) or [None, ""])[1].strip()
    return (disp or dom or "알 수 없는 곳")[:30], False


def match_mail(mail: dict) -> dict | None:
    if {"CATEGORY_PROMOTIONS", "SENT", "DRAFT"} & set(mail.get("labels", [])) or AD.search(mail["subject"]):
        return None
    subj, head = mail["subject"], f"{mail.get('snippet', '')} {mail.get('body', '')[:400]}"
    if CHANGED.search(subj):
        kind = "변경"
    elif LOGIN.search(subj):
        kind = "로그인"
    elif GENERIC.search(subj):
        kind = "변경" if CHANGED.search(head) else "로그인" if LOGIN.search(head) else "보안 알림"
    else:
        return None
    service, genuine = _service(mail["from"])
    if not genuine and mail.get("unsubscribe"):  # 모르는 곳의 대량 메일 (뉴스레터 제목이 우연히 맞은 것)
        return None
    if re.search(r"차단(했|되|됐|됨|하였)|blocked|prevented", f"{subj} {head}", re.I):
        kind += " 차단됨"
    return {"service": service, "genuine": genuine, "kind": kind}


def is_login_mail(mail: dict) -> bool:
    return match_mail(mail) is not None


def _where(text: str) -> str:
    """언제·어디서 (있으면): 기기와 지역 한두 개만."""
    out = []
    for rx in (r"(?:^|\n)\s*(?:기기|접속 기기|Device)\s*[:：\n]\s*([A-Za-z가-힣0-9 .\-]{2,30}?)(?:\n|,|$)", r"(?:^|\n)\s*(?:위치|접속 위치|지역|국가|Location)\s*[:：\n]\s*([A-Za-z가-힣 ,]{2,30}?)(?:\n|$)"):
        if m := re.search(rx, text):
            out.append(m.group(1).strip())
    return ", ".join(out)


def _raise(rid: str, ts: float, hit: dict, source: str, where: str = "") -> None:
    from . import mailbrain
    if any(r["id"] == rid for r in mailbrain._rows(LOG)):
        return
    mailbrain._append(LOG, {"id": rid, "ts": ts, "source": source, "where": where, **hit})
    if time.time() - ts > ALERT_WINDOW_S:
        return
    svc, link = hit["service"], "문자 속 링크는 누르지 말고" if source == "문자" else "링크는 누르지 말고"
    if not hit["genuine"]:
        title, text = "🎣 피싱 의심", (f"{svc} 이름으로 보안 안내가 {source}로 왔는데, 보낸 곳이 진짜인지 확인되지 않아요. {link} 무시하시거나 공식 앱에서 확인하세요.")
    elif hit["kind"].startswith("변경"):
        title, text = "🔐 계정 정보 변경", f"{svc} 계정의 비밀번호나 보안 설정이 바뀌었다는 안내가 왔어요. 직접 하신 게 아니면 지금 바로 {svc} 앱에서 비밀번호를 바꾸세요. {link}요."
    elif "차단" in hit["kind"]:
        title, text = "🛡 로그인 차단", f"{svc}에서 낯선 로그인 시도를 막았다고 해요. 본인이 아니면 {svc} 앱에서 비밀번호를 바꾸세요."
    else:
        at = f" ({where})" if where else ""
        title, text = "🔐 새 로그인", f"{svc} 계정에 새 로그인 안내가 왔어요{at}. 본인이면 괜찮고, 아니면 {link} {svc} 앱에서 비밀번호를 바꾸세요."
    text = text.replace("누르지 말고요.", "누르지 마세요.")
    guard.record("account", "medium", f"{svc} {hit['kind']} 안내", {"key": rid, "source": source, "genuine": hit["genuine"]})
    notify.deliver(title, text, voice=not mailbrain._quiet_now(), background=True)


def on_mail(mail: dict) -> None:
    hit = match_mail(mail)
    if hit:
        _raise(f"mail:{mail['id']}", mail["date_ts"], hit, "메일", _where(mail.get("body", "")[:1500]))


BRAND = re.compile("|".join(sorted({re.escape(v) for v in SERVICES.values() if len(v) > 1}, key=len, reverse=True)), re.I)


def on_text(rid: str, ts: float, text: str, source: str, trusted_app: bool = False) -> None:
    """휴대폰 문자·알림. 문자는 발신 번호를 속일 수 있어서 링크가 있으면 피싱 의심으로 본다."""
    if AD.search(text):
        return
    kind = "변경" if CHANGED.search(text) else "로그인" if LOGIN.search(text) else None
    if not kind:
        return
    if re.search(r"차단", text):
        kind += " 차단됨"
    b = BRAND.search(text)
    genuine = trusted_app or not re.search(r"https?://|bit\.ly|\b[\w\-]+\.(com|net|kr|me|ly)/", text)
    _raise(rid, ts, {"service": b.group(0) if b else "어떤 서비스", "genuine": genuine, "kind": kind}, source)


def recent(days: int = 30) -> list[dict]:
    from . import mailbrain
    since = time.time() - days * 86400
    return [{"when": datetime.fromtimestamp(r["ts"]).strftime("%m/%d %H:%M"), "service": r["service"], "kind": r["kind"],
             "source": r["source"], "sender_verified": r["genuine"], "where": r.get("where", "")}
            for r in sorted(mailbrain._rows(LOG), key=lambda r: -r["ts"]) if r["ts"] >= since][:30]


def register() -> None:
    mailwatch.register("loginwatch", on_mail)
