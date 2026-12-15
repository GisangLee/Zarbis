"""자비스가 스스로 하는 예약·반복 작업을 자비스(Claude)도 알고 바꿀 수 있게 한다.

실제 실행은 server.py의 widgets() 루프가 한다. 여기 적힌 주기는 그 루프와 맞춰야 한다.
"""

import re
import time
from datetime import datetime, timedelta

from . import deepwatch, mcp, report, system

# server.py widgets() 루프의 실제 주기
BACKGROUND = [
    ("네트워크 보안 감시", "3분마다", "새 기기·공유기 위장·새로 열린 포트·외부 유입 연결·자비스 무단 접근을 기록"),
    ("관리자 감시 모드 패킷 분석", "1분마다", "감시 모드가 켜져 있을 때만: 포트 스캔·비밀번호 대입·ARP 스푸핑 탐지"),
    ("오늘 할 일·일정 갱신", "5분마다", "Google 캘린더·할 일을 화면 TODAY 패널에"),
    ("날씨 갱신", "15분마다", "현재 위치 기준"),
    ("시스템 상태", "2초마다", "CPU·메모리·디스크·배터리·네트워크 속도"),
]


def _phone() -> dict:
    from . import phone
    st = phone._settings()
    return {"setup_missing": phone.missing(),
            "call_before_calendar_events": f"{st['event_reminder_minutes']}분 전" if st["event_reminder_minutes"] else "꺼짐",
            "call_after_morning_security_report": st["security_report_call"],
            "welcome_home_call": "귀가 감지 시 지난 24시간 주의 이상 보안 기록을 1분 안에 브리핑" if st["welcome_call"] else "꺼짐",
            "no_automatic_calls_during": st["quiet_hours"] or "없음", "sms_if_unanswered": st["sms_fallback"]}


def _next_brief(bt: str) -> str:
    if not bt:
        return "꺼짐"
    hh, mm = (int(x) for x in bt.split(":"))
    now = datetime.now()
    today_done = report.last_done() == now.strftime("%Y-%m-%d")
    nxt = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if today_done or now >= nxt.replace(hour=max(12, hh + 2), minute=0):
        nxt += timedelta(days=1)
    elif now >= nxt:
        return "지금 (자비스가 대기 상태가 되면 바로)"
    return nxt.strftime("%m월 %d일 %H:%M")


def _presence() -> dict:
    try:
        from .. import presence
        st = presence.status()
        if not st["registered"]:
            return {"enabled": False, "note": "휴대폰 미등록. '내 폰 등록해줘'로 등록하면 귀가 감지·외출 모드가 켜진다."}
        return {"enabled": True, "state": st["state"], "since": st["since"], "check_every": "30초",
                "away_after_min": st["settings"]["away_after_min"],
                "on_leave": "음악 일시정지·화면 끄기·관리자 감시 자동 시작·위험 경보 시 전화",
                "on_arrive": "환영 인사 + 날씨·일정·할 일·메일·외출 중 보안 기록 브리핑"}
    except Exception as e:
        return {"error": str(e)[:120]}


def _routine() -> dict:
    try:
        from .. import routines
        return routines.settings_text()
    except Exception as e:
        return {"error": str(e)[:100]}


def _brains() -> dict:
    """자비스가 어떤 AI로 답하는지 (Claude 한도·예비 두뇌 포함)."""
    from .. import local_llm, usage
    try:
        local_ok = local_llm.available()
    except Exception:
        local_ok = False
    return {
        "main": "Claude (claude -p, 구독). 5시간 사용량 70%부터 가벼운 모델(Haiku)로 자동 전환, 80%·95%에 화면·텔레그램 알림",
        "quick_commands": "시간·날짜·날씨·볼륨·음악·타이머·'잘게'·사용량 질문은 AI 없이 바로 처리 (한도와 무관)",
        "fallback_local_ai": {"engine": f"Ollama {local_llm.MODEL}", "ready_now": local_ok,
                              "when": "Claude 사용 한도에 걸린 동안에만 대신 답함 (평소에는 쓰지 않음)",
                              "can": "날씨·일정·할 일·음악·타이머·지도·메모", "cannot": "메일·삭제·전화·보안 설정"},
        "usage_now": usage.speech(),
    }


@mcp.tool()
def jarvis_schedule(action: str = "list", time_hhmm: str = "") -> dict | str:
    """What JARVIS does automatically on a schedule, and change it. ALWAYS use this for questions like
    "매일 아침 보안 보고서 하도록 돼 있어?", "자동으로 뭐 하고 있어?", "예약된 작업 뭐 있어?", "보고 시간 바꿔줘",
    and questions about JARVIS itself: "올라마도 같이 써?", "한도 걸리면 어떻게 돼?", "지금 어떤 AI로 답해?" (see 'brains').
    action: 'list' (default) | 'set_brief' (time_hhmm "07:30", or "off" to disable the daily morning security
    report) | 'run_brief' (run the morning security report right now, same as security_report).
    The daily morning security report: at the set time JARVIS runs a full security audit + network check, saves a
    report file and briefs the user by voice (only while JARVIS is running and idle; if the computer was asleep it
    reports the first time it is awake before noon)."""
    if action == "set_brief":
        v = time_hhmm.strip().lower()
        if v in ("off", "끔", "끄기", "none", ""):
            report.BRIEF_FILE.write_text("off")
            return "Daily morning security report turned OFF."
        m = re.match(r"^(\d{1,2})(?::(\d{2}))?$", v)
        if not m or int(m.group(1)) > 23 or int(m.group(2) or 0) > 59:
            return "Give the time as HH:MM, e.g. 07:30."
        t = f"{int(m.group(1)):02d}:{int(m.group(2) or 0):02d}"
        report.BRIEF_FILE.write_text(t)
        return f"Daily morning security report set to {t}. Next: {_next_brief(t)}."
    if action == "run_brief":
        report.mark_done()
        return report.build(24, full=True)
    bt = report.brief_time()
    timers = system.list_timers()
    return {
        "daily_security_report": {
            "enabled": bool(bt), "time": bt or None, "next_run": _next_brief(bt),
            "last_run": report.last_done() or "아직 없음",
            "what": "전체 보안 검사(악성코드·패킷·취약점·프로세스·해킹 도구·root 탈취 시도·커널·OS 로그) + 네트워크 점검 → "
                    "보고서 파일 저장 → 음성 요약",
            "condition": "자비스가 켜져 있고 대기 중일 때. 그 시각에 꺼져 있었으면 그날 정오 전 처음 켜져 있을 때.",
            "reports_folder": str(report.REPORT_DIR),
        },
        "background_jobs": [{"name": n, "every": e, "what": w} for n, e, w in BACKGROUND],
        "phone_calls": _phone(),
        "home_presence": _presence(),
        "admin_monitor_mode": "켜짐" if deepwatch.active() else "꺼짐",
        "daily_routine": _routine(),
        "brains": _brains(),
        "user_timers_alarms": timers,
        "note": "모든 예약 작업은 자비스가 실행 중일 때만 돈다(운영 서비스 com.jarvis.app 또는 ./run.sh).",
    }
