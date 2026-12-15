"""보안 요약 보고: 매일 아침(기본 08:00) 자동으로, 또는 "보안 보고해줘"라고 하면.

새로 점검(security_scan)하고, 지난 24시간의 보안 기록과 합쳐 말로 짧게 보고한다.
보고서는 data/security/reports/YYYY-MM-DD.md 로도 남는다.
컴퓨터가 08:00에 잠자고 있었다면, 그날 처음 깨어 있을 때 보고한다.
"""

import os
import time
from collections import Counter

from .. import guard
from . import deepwatch, mcp, netguard

REPORT_DIR = guard.SEC_DIR / "reports"
REPORT_DIR.mkdir(exist_ok=True)
LAST = guard.SEC_DIR / "last_report"
BRIEF_TIME = os.environ.get("JARVIS_SECURITY_BRIEF_TIME", "08:00")  # 비우면 자동 보고 끔
BRIEF_FILE = guard.SEC_DIR / "brief_time"  # 음성으로 바꾼 시각 ("off"면 끔). .env보다 우선


def brief_time() -> str:
    """현재 아침 보고 시각 "HH:MM" (꺼져 있으면 "")."""
    if BRIEF_FILE.exists():
        v = BRIEF_FILE.read_text().strip()
        return "" if v == "off" else v
    return BRIEF_TIME


def build(hours: float = 24, full: bool = False) -> dict:
    """full=True면 전체 보안 검사(악성코드·로그·프로세스 등 8개 영역)까지 함께 돌린다 (아침 보고)."""
    audit_res = None
    if full:
        from . import audit
        try:
            audit_res = audit.run_audit(hours, emit=False)
        except Exception as e:  # 전체 검사가 실패해도 기본 보고는 한다
            audit_res = {"verdict": "실패", "high": 0, "medium": 0, "sections": [], "error": str(e)}
    scan = netguard.security_scan()
    evs = [e for e in guard.recent(hours, limit=500) if e["kind"] not in ("deep_monitor", "hardening")]
    sev = Counter(e["severity"] for e in evs)
    kinds = Counter(e["title"] for e in evs)
    risks = [r for r in scan["risks"] if r["level"] in ("high", "medium")]
    deep = deepwatch.active()

    s = []
    if scan["intrusion_signs"] or sev.get("high"):
        s.append(f"지난 {int(hours)}시간 동안 위험 경보가 {sev.get('high', 0)}건 있었어요.")
        top = [t for t, _ in kinds.most_common(2)]
        if top:
            s.append(f"주요 내용은 {', '.join(top)}이에요.")
    else:
        s.append(f"지난 {int(hours)}시간 동안 침입 흔적은 없었어요.")
        if evs:
            s.append(f"참고할 기록이 {len(evs)}건 있어요. {kinds.most_common(1)[0][0]} 같은 거예요.")
    new_dev = [e for e in evs if e["kind"] == "new_device"]
    if new_dev:
        s.append(f"처음 보는 기기가 {len(new_dev)}대 접속했어요.")
    if risks:
        s.append(f"아직 남은 위험은 {len(risks)}가지인데, 가장 중요한 건 {risks[0]['title'].split('.')[0]}예요.")
    else:
        s.append("남아 있는 위험 요소도 없어요.")
    if audit_res and audit_res.get("sections"):
        bad = [f"{x['name']}" for x in audit_res["sections"] if x["status"] in ("alert", "warn")]
        s.insert(1, f"전체 보안 검사 결과는 '{audit_res['verdict']}'이고, 위험 {audit_res['high']}건, 주의 {audit_res['medium']}건이에요."
                 + (f" {', '.join(bad[:3])} 쪽을 확인해 보세요." if bad else ""))
    s.append("관리자 감시 모드가 켜져 있어요." if deep else "더 촘촘히 지키려면 관리자 감시 모드를 켜 보세요.")
    text = " ".join(s[:6])

    day = time.strftime("%Y-%m-%d")
    md = [f"# 보안 요약 {day}", "", f"**판정:** {scan['verdict']}", "", text, "", f"## 지난 {int(hours)}시간 기록 ({len(evs)}건)"]
    md += [f"- {e['time']} [{e['severity']}] {e['title']} {e['detail'].get('reason', '')}" for e in evs[-30:]] or ["- 없음"]
    md += ["", "## 남은 위험"] + ([f"- [{r['level']}] {r['title']} → {r['fix']}" for r in scan["risks"]] or ["- 없음"])
    if audit_res:
        md += ["", f"## 전체 보안 검사: {audit_res['verdict']}", f"상세: {audit_res.get('saved', audit_res.get('error', ''))}"]
        for x in audit_res.get("sections", []):
            md += [f"- {x['name']}: {x['status']}"] + [f"  - [{y['level']}] {y['title']}" for y in x["findings"] if y["level"] != "low"]
    (REPORT_DIR / f"{day}.md").write_text("\n".join(md), encoding="utf-8")
    return {"speech": text, "verdict": scan["verdict"], "events_by_severity": dict(sev),
            "events": [{"time": e["time"], "severity": e["severity"], "title": e["title"]} for e in evs[-10:]],
            "open_risks": risks, "deep_monitor": deep, "saved": str(REPORT_DIR / f"{day}.md"),
            "full_audit": {k: audit_res[k] for k in ("verdict", "high", "medium") if k in audit_res} if audit_res else None}


@mcp.tool()
def security_report(hours: float = 24) -> dict:
    """Security summary report: runs a fresh check and summarizes the last N hours of security events
    ("보안 보고해줘", "밤사이 별일 없었어?"). Speak the 'speech' field (you may rephrase slightly)."""
    return build(hours)


def due() -> bool:
    """오늘 보고할 시간이 됐고 아직 안 했으면 True."""
    bt = brief_time()
    if not bt:
        return False
    try:
        hh, mm = (int(x) for x in bt.split(":"))
    except ValueError:
        return False
    now = time.localtime()
    today = time.strftime("%Y-%m-%d")
    done = LAST.read_text().strip() if LAST.exists() else ""
    # 아침 보고이므로 정오까지만 (컴퓨터가 8시에 자고 있었으면 깨어난 뒤, 단 오전 중에)
    return done != today and (now.tm_hour, now.tm_min) >= (hh, mm) and now.tm_hour < max(12, hh + 2)


def mark_done() -> None:
    LAST.write_text(time.strftime("%Y-%m-%d"))


def last_done() -> str:
    return LAST.read_text().strip() if LAST.exists() else ""
