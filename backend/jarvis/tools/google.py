"""Google 캘린더 / Gmail / Tasks(할 일).

준비: Google Cloud 콘솔에서 OAuth 클라이언트(데스크톱 앱)를 만들어 secrets/google_credentials.json에 두고,
run 스크립트(또는 `uv run python -m jarvis.setup`)를 실행하면 브라우저 로그인 창이 뜬다.
"""

import base64
import json
import logging
import re
import threading
from datetime import datetime, timedelta, timezone
from email.mime.text import MIMEText
from functools import wraps

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from .. import events
from ..config import GOOGLE_CREDENTIALS, GOOGLE_TOKEN
from . import mcp
from .confirm import propose

log = logging.getLogger("jarvis.google")

SCOPES = [
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/tasks",
]
# 로그인할 때만 함께 요청하는 권한 (이미 받은 토큰을 불러올 때는 위 SCOPES 만 씀 → 새 권한이 없어도 기존 기능은 그대로)
EXTRA_SCOPES = [
    "https://www.googleapis.com/auth/contacts.readonly",  # 사람 기억: 생일·연락처
]


def has_scope(scope: str) -> bool:
    try:
        return scope in json.loads(GOOGLE_TOKEN.read_text()).get("scopes", [])
    except (OSError, ValueError):
        return False
NOT_CONFIGURED = (
    "Google is not connected (login expired or never done). Ask the user whether to open the Google login window "
    "now; if yes, call google_login (they click '허용' in the browser)."
)

_lock = threading.Lock()
_services: dict[str, object] = {}


def _client_id() -> str:
    import json
    try:
        d = json.loads(GOOGLE_CREDENTIALS.read_text())
        return (d.get("installed") or d.get("web") or {}).get("client_id", "")
    except (OSError, ValueError):
        return ""


def load_credentials() -> Credentials | None:
    """저장된 로그인 정보. 쓸 수 없게 된 경우(클라이언트 비밀 교체, 테스트 모드 7일 만료, 권한 해제)에는
    토큰 파일을 스스로 지워서, 다음 실행 때 로그인 창이 자동으로 뜨게 한다."""
    from google.auth.exceptions import RefreshError

    if not GOOGLE_TOKEN.exists():
        return None
    creds = Credentials.from_authorized_user_file(str(GOOGLE_TOKEN), SCOPES)
    cid = _client_id()
    if cid and creds.client_id and creds.client_id != cid:  # 새 클라이언트로 바꿈 → 다시 로그인
        GOOGLE_TOKEN.unlink(missing_ok=True)
        _services.clear(); _services["_gen"] = __import__("time").time()  # 스레드별 클라이언트도 새로 만들게
        return None
    if not creds.valid and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except RefreshError:  # 만료·해제: 다시 로그인해야 함
            log.info("google token expired or revoked; login needed")
            GOOGLE_TOKEN.unlink(missing_ok=True)
            _services.clear(); _services["_gen"] = __import__("time").time()  # 스레드별 클라이언트도 새로 만들게
            return None
        GOOGLE_TOKEN.write_text(creds.to_json(), encoding="utf-8")
    return creds if creds.valid else None


def login() -> bool:
    """브라우저로 Google 로그인 (setup에서 호출)."""
    if not GOOGLE_CREDENTIALS.exists():
        return False
    flow = InstalledAppFlow.from_client_secrets_file(str(GOOGLE_CREDENTIALS), SCOPES + EXTRA_SCOPES)
    # localhost 대신 127.0.0.1: macOS 브라우저가 localhost를 IPv6(::1)로 연결해 응답을 못 받는 문제 방지
    creds = flow.run_local_server(host="127.0.0.1", port=0, open_browser=True,
                                  success_message="Google 응답을 받았습니다. 이 창은 닫고 자비스 화면(터미널)에서 결과를 확인하세요.")
    GOOGLE_TOKEN.write_text(creds.to_json(), encoding="utf-8")
    _services.clear(); _services["_gen"] = __import__("time").time()  # 스레드별 클라이언트도 새로 만들게
    return True


_login_lock = threading.Lock()


@mcp.tool()
def google_login() -> str:
    """Open the Google sign-in window in the browser to (re)connect Calendar, Gmail and Tasks. Use when the user
    says "구글 다시 로그인", or when Google tools say login is needed and the user agrees. The user must click
    '허용' in the browser themselves."""
    if not GOOGLE_CREDENTIALS.exists():
        return "backend/secrets/google_credentials.json 이 없어요. Google Cloud에서 OAuth 클라이언트를 받아 넣어야 해요."
    if not _login_lock.acquire(blocking=False):
        return "로그인 창이 이미 열려 있어요. 브라우저에서 계정을 고르고 '허용'을 눌러 주세요."

    def run() -> None:
        try:
            login()
            events.emit("notice", text="Google 다시 연결됨")
        except Exception as e:
            log.warning("google login failed: %s", e)
        finally:
            _login_lock.release()

    threading.Thread(target=run, daemon=True).start()
    return "브라우저에 Google 로그인 창을 열었어요. 계정을 고르고 '허용'을 누르면 바로 다시 연결돼요 (2분 안에)."


def is_connected() -> bool:
    try:
        return load_credentials() is not None
    except Exception:
        return False


_tls = threading.local()


def _service(name: str, version: str):
    """스레드마다 따로 만든다: httplib2 연결은 스레드끼리 나눠 쓰면 SSL 오류가 난다."""
    cache = getattr(_tls, "services", None)
    if cache is None or cache.get("_gen") != _services.get("_gen"):
        cache = _tls.services = {"_gen": _services.get("_gen")}
    if name not in cache:
        with _lock:
            creds = load_credentials()
        if not creds:
            raise LookupError
        cache[name] = build(name, version, credentials=creds, cache_discovery=False)
    return cache[name]


def google_tool(fn):
    """미연결/오류를 모델이 이해할 수 있는 문장으로 바꿔 준다."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except LookupError:
            return NOT_CONFIGURED
        except Exception as e:
            log.exception("google tool failed")
            return f"Google API error: {e}"
    return mcp.tool()(wrapper)


# ── 화면(Task 보드) 알림 ─────────────────────────────────────────
dirty = threading.Event()  # 할 일·일정이 바뀌면 켜진다 → 서버가 오늘 요약을 바로 다시 보낸다


def _board(kind: str, **data) -> None:
    try:
        events.emit("task", kind=kind, **data)
    except Exception:
        pass


def _event_item(e: dict) -> dict:
    start = e["start"].get("dateTime", e["start"].get("date"))
    return {"id": e["id"], "title": e.get("summary", "(제목 없음)"), "start": start,
            "end": e["end"].get("dateTime", e["end"].get("date")), "location": e.get("location", ""),
            "all_day": "date" in e["start"]}


def _task_item(t: dict) -> dict:
    return {"id": t["id"], "title": t.get("title", ""), "due": t.get("due", "")[:10],
            "notes": t.get("notes", ""), "status": t.get("status"), "completed": t.get("completed", "")}


def today_board() -> dict:
    """화면용 오늘 요약: 남은 할 일 + 오늘 끝낸 할 일 + 오늘 일정."""
    if load_credentials() is None:
        return {"connected": False}
    start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).astimezone()
    evs = _service("calendar", "v3").events().list(
        calendarId="primary", timeMin=start.isoformat(), timeMax=(start + timedelta(days=1)).isoformat(),
        singleEvents=True, orderBy="startTime", maxResults=30).execute().get("items", [])
    ts = _service("tasks", "v1").tasks().list(
        tasklist="@default", showCompleted=True, showHidden=True, maxResults=100,
        completedMin=start.astimezone(timezone.utc).isoformat()).execute().get("items", [])
    open_ts = _service("tasks", "v1").tasks().list(
        tasklist="@default", showCompleted=False, maxResults=100).execute().get("items", [])
    seen, tasks = set(), []
    for t in open_ts + ts:
        if t["id"] not in seen:
            seen.add(t["id"])
            tasks.append(_task_item(t))
    return {"connected": True, "date": start.date().isoformat(),
            "events": [_event_item(e) for e in evs], "tasks": tasks}


def _iso(dt_str: str) -> str:
    """'2026-12-14T15:00' 같은 로컬 시각에 시간대를 붙인다."""
    dt = datetime.fromisoformat(dt_str)
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt.isoformat()


# ── 캘린더 ──────────────────────────────────────────────────────
@google_tool
def calendar_list_events(start_date: str = "", days: int = 1) -> list[dict] | str:
    """List events on the primary Google Calendar. start_date 'YYYY-MM-DD' (default today), days = how many days."""
    start = datetime.fromisoformat(start_date) if start_date else datetime.now()
    start = start.replace(hour=0, minute=0, second=0, microsecond=0).astimezone()
    end = start + timedelta(days=max(1, days))
    res = _service("calendar", "v3").events().list(
        calendarId="primary", timeMin=start.isoformat(), timeMax=end.isoformat(),
        singleEvents=True, orderBy="startTime", maxResults=25,
    ).execute()
    items = [_event_item(e) for e in res.get("items", [])]
    _board("events", items=items, start=start.date().isoformat(), days=max(1, days))
    return [{k: e[k] for k in ("id", "title", "start", "end", "location")} for e in items]


@google_tool
def calendar_create_event(title: str, start: str, end: str = "", duration_minutes: int = 60,
                          location: str = "", all_day: bool = False) -> str:
    """Create a Google Calendar event. start/end are local ISO datetimes like '2026-12-14T15:00'
    (or 'YYYY-MM-DD' with all_day=true). Tell the user what was created."""
    if all_day:
        day = datetime.fromisoformat(start).date()
        body = {"start": {"date": day.isoformat()}, "end": {"date": (day + timedelta(days=1)).isoformat()}}
    else:
        s = datetime.fromisoformat(_iso(start))
        e = datetime.fromisoformat(_iso(end)) if end else s + timedelta(minutes=duration_minutes)
        body = {"start": {"dateTime": s.isoformat()}, "end": {"dateTime": e.isoformat()}}
    body.update(summary=title, location=location)
    _board("step", label="시간 충돌 검사")
    ev = _service("calendar", "v3").events().insert(calendarId="primary", body=body).execute()
    _board("event_added", item=_event_item(ev))
    dirty.set()
    warn = ""
    try:
        from .. import calguard
        days = max(1, (s.date() - datetime.now().date()).days + 2) if not all_day else 1
        hits = [c for c in calguard.find(min(days, 31)) if ev["id"] in (c["a"]["id"], c["b"]["id"])]
        if hits:
            warn = " WARNING, tell the user: " + " ".join(c["say"] for c in hits)
    except Exception:
        pass
    return f"Created event '{title}' (id={ev['id']}).{warn}"


@google_tool
def calendar_delete_event(event_id: str, description: str) -> str:
    """Propose deleting an event (requires user confirmation). description = title and time, for read-back."""
    def run() -> str:
        _service("calendar", "v3").events().delete(calendarId="primary", eventId=event_id).execute()
        _board("event_deleted", id=event_id, summary=description)
        dirty.set()
        return f"Deleted event: {description}."
    _board("pending", id=event_id, summary=f"일정 삭제: {description}")
    return propose(f"delete calendar event '{description}'", run)


# ── Gmail ───────────────────────────────────────────────────────
def _header(msg: dict, name: str) -> str:
    return next((h["value"] for h in msg["payload"].get("headers", []) if h["name"].lower() == name.lower()), "")


def _body_text(payload: dict) -> str:
    if payload.get("mimeType") == "text/plain" and payload.get("body", {}).get("data"):
        return base64.urlsafe_b64decode(payload["body"]["data"]).decode("utf-8", "replace")
    for part in payload.get("parts", []) or []:
        text = _body_text(part)
        if text:
            return text
    if payload.get("mimeType") == "text/html" and payload.get("body", {}).get("data"):
        html = base64.urlsafe_b64decode(payload["body"]["data"]).decode("utf-8", "replace")
        return re.sub(r"<[^>]+>", " ", html)
    return ""


@google_tool
def gmail_search(query: str = "is:unread in:inbox", max_results: int = 5) -> list[dict] | str:
    """Search Gmail with Gmail search syntax (e.g. 'is:unread', 'from:boss newer_than:2d').
    Returns sender, subject, date and a short snippet."""
    gm = _service("gmail", "v1")
    ids = gm.users().messages().list(userId="me", q=query, maxResults=min(max_results, 10)).execute()
    out = []
    for m in ids.get("messages", []):
        msg = gm.users().messages().get(userId="me", id=m["id"], format="metadata",
                                        metadataHeaders=["From", "Subject", "Date"]).execute()
        out.append({"id": m["id"], "from": _header(msg, "From"), "subject": _header(msg, "Subject"),
                    "date": _header(msg, "Date"), "snippet": msg.get("snippet", "")})
    return out


@google_tool
def gmail_read(message_id: str) -> dict | str:
    """Read the body of one email (truncated)."""
    msg = _service("gmail", "v1").users().messages().get(userId="me", id=message_id, format="full").execute()
    return {"from": _header(msg, "From"), "subject": _header(msg, "Subject"),
            "date": _header(msg, "Date"), "body": _body_text(msg["payload"]).strip()[:3000]}


@google_tool
def gmail_send(to: str, subject: str, body: str) -> str:
    """Propose sending an email (requires user confirmation before it is actually sent).
    'to' must be an email address; use gmail_search to find someone's address if needed."""
    def run() -> str:
        mime = MIMEText(body, "plain", "utf-8")
        mime["to"], mime["subject"] = to, subject
        raw = base64.urlsafe_b64encode(mime.as_bytes()).decode()
        _service("gmail", "v1").users().messages().send(userId="me", body={"raw": raw}).execute()
        return f"Email sent to {to}."
    return propose(f"send an email to {to} with subject '{subject}': {body[:200]}", run)


# ── Tasks (할 일) ───────────────────────────────────────────────
@google_tool
def tasks_list(show_completed: bool = False) -> list[dict] | str:
    """List to-dos from the default Google Tasks list (syncs with the phone's Google Tasks app)."""
    res = _service("tasks", "v1").tasks().list(
        tasklist="@default", showCompleted=show_completed, showHidden=show_completed, maxResults=50).execute()
    items = [_task_item(t) for t in res.get("items", [])]
    _board("tasks", items=items)
    return [{k: t[k] for k in ("id", "title", "due", "notes", "status")} for t in items]


@google_tool
def tasks_add(title: str, due_date: str = "", notes: str = "") -> str:
    """Add a to-do to Google Tasks. due_date 'YYYY-MM-DD' optional."""
    body = {"title": title, "notes": notes}
    if due_date:
        body["due"] = f"{due_date}T00:00:00.000Z"
    t = _service("tasks", "v1").tasks().insert(tasklist="@default", body=body).execute()
    _board("task_added", item=_task_item(t))
    dirty.set()
    return f"Added to-do '{title}'."


@google_tool
def tasks_complete(task_id: str) -> str:
    """Mark a to-do as done."""
    t = _service("tasks", "v1").tasks().patch(tasklist="@default", task=task_id,
                                              body={"status": "completed"}).execute()
    _board("task_done", item=_task_item(t))
    dirty.set()
    return "Marked as done."
