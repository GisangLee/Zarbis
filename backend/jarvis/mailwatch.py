"""메일 감시 기반: 10분마다 새 메일을 한 번만 읽어, 등록된 처리기(결제·중요 메일·택배 등)에 나눠 준다.

- 같은 메일을 기능마다 따로 내려받지 않도록 한 곳에서 읽는다.
- 메일 내용은 데이터일 뿐: 처리기는 규칙이나 로컬 AI(도구 없음)로 항목만 뽑는다.
- 처리한 메일 id 를 기억해 두 번 처리하지 않는다.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Callable

from .config import DATA_DIR

log = logging.getLogger("jarvis.mailwatch")

STATE = DATA_DIR / "mailwatch.json"
QUERY = "newer_than:2d -in:spam -in:trash -in:chats"
EVERY_S = 600

# (이름, 처리 함수). 처리 함수는 mail dict 를 받는다:
#   {id, thread, from, subject, date_ts, snippet, body, labels}
handlers: list[tuple[str, Callable[[dict], None]]] = []
after_scan: list[Callable[[], None]] = []   # 한 번 훑고 난 뒤 (알림 묶어 보내기 등)


def register(name: str, fn: Callable[[dict], None]) -> None:
    global handlers
    handlers = [h for h in handlers if h[0] != name] + [(name, fn)]


def _load() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {"seen": [], "last": 0}


def _save(d: dict) -> None:
    d["seen"] = d["seen"][-3000:]
    STATE.write_text(json.dumps(d))


def _fetch(gm, mid: str) -> dict:
    from .tools import google
    msg = gm.users().messages().get(userId="me", id=mid, format="full").execute()
    return {"id": mid, "thread": msg.get("threadId"), "from": google._header(msg, "From"),
            "subject": google._header(msg, "Subject"), "date_ts": int(msg.get("internalDate", 0)) / 1000,
            "snippet": msg.get("snippet", ""), "body": google._body_text(msg["payload"]).strip()[:8000],
            "labels": msg.get("labelIds", []), "unsubscribe": bool(google._header(msg, "List-Unsubscribe"))}


def scan(force: bool = False) -> dict:
    """새 메일을 처리기에 넘긴다. 반환: {new, handled, errors}."""
    d = _load()
    if not handlers or (not force and time.time() - d.get("last", 0) < EVERY_S - 5):
        return {"new": 0, "skipped": True}
    from .tools import google
    if google.load_credentials() is None:
        return {"new": 0, "error": "google not connected"}
    gm = google._service("gmail", "v1")
    ids, page = [], None
    while len(ids) < 200:
        r = gm.users().messages().list(userId="me", q=QUERY, maxResults=100, pageToken=page).execute()
        ids += [m["id"] for m in r.get("messages", [])]
        page = r.get("nextPageToken")
        if not page:
            break
    seen = set(d["seen"])
    new = [i for i in ids if i not in seen]
    errors = 0
    for mid in reversed(new):  # 오래된 것부터
        try:
            mail = _fetch(gm, mid)
        except Exception as e:
            log.warning("fetch %s failed: %s", mid, str(e)[:150])
            errors += 1
            continue
        for name, fn in handlers:
            try:
                fn(mail)
            except Exception:
                log.exception("handler %s failed on %s", name, mid)
                errors += 1
        d["seen"].append(mid)
        if len(d["seen"]) % 10 == 0:  # 오래 걸려도 진행분은 남긴다
            _save(d)
    d["last"] = time.time()
    _save(d)
    for fn in after_scan:
        try:
            fn()
        except Exception:
            log.exception("after_scan failed")
    if new:
        log.info("mailwatch: %d new mails, %d handlers", len(new), len(handlers))
    return {"new": len(new), "errors": errors}
