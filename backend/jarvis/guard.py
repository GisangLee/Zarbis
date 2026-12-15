"""자비스 자체 보호 + 보안 이벤트 기록.

1) 접속 잠금 (ASGI 미들웨어)
   - /mcp(메일·캘린더 등 모든 도구): 자비스만 아는 토큰(Authorization: Bearer)이 있어야 한다.
     같은 컴퓨터의 다른 프로그램이나 악성 웹페이지가 도구를 직접 부르는 것을 막는다.
   - /ws(화면): 자비스 화면 주소(localhost:3000)에서 온 연결만 받는다.
   - 모든 요청: Host가 127.0.0.1/localhost여야 한다 (DNS 리바인딩 공격 차단).
   막힌 시도는 보안 이벤트로 남는다 → "공격이 있었어?"에 실제 기록으로 답한다.
2) 보안 이벤트 로그: data/security/events.jsonl (자비스 차단 기록 + 네트워크 감시 결과)
"""

import hmac
import json
import logging
import os
import secrets
import threading
import time
from collections import deque

from . import events
from .config import DATA_DIR, PORT, SECRETS_DIR

log = logging.getLogger("jarvis.guard")

SEC_DIR = DATA_DIR / "security"
SEC_DIR.mkdir(exist_ok=True)
EVENTS_FILE = SEC_DIR / "events.jsonl"
TOKEN_FILE = SECRETS_DIR / "jarvis_token"

ALLOWED_ORIGINS = {
    o.strip() for o in os.environ.get(
        "JARVIS_ALLOWED_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",") if o.strip()
}
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}", "127.0.0.1", "localhost"}
# 휴대폰 웹앱: Tailscale(내 기기끼리만 연결되는 비공개 망)의 HTTPS 주소로 들어온 요청.
# tailscale serve 가 화면(/ws)만 넘겨 주고, 보낸 기기의 Tailscale 계정을 머리글에 붙인다.
TAILNET_HOST = os.environ.get("JARVIS_TAILNET_HOST", "").strip()
TAILNET_PATHS = ("/ws", "/api/voice")  # 휴대폰에서 쓸 수 있는 것은 이것뿐 (/mcp 도구 서버는 절대 안 됨)


def token() -> str:
    """자비스 내부 토큰 (처음 실행 때 만들고, 본인만 읽을 수 있게 저장)."""
    if TOKEN_FILE.exists():
        t = TOKEN_FILE.read_text().strip()
        if t:
            return t
    t = secrets.token_urlsafe(32)
    TOKEN_FILE.write_text(t)
    os.chmod(TOKEN_FILE, 0o600)
    return t


TOKEN = token()

# ── 보안 이벤트 ─────────────────────────────────────────────────
_lock = threading.Lock()
_recent_keys: dict[str, float] = {}  # 같은 경보가 몇 초마다 쌓이지 않게


def record(kind: str, severity: str, title: str, detail: dict | None = None, dedupe_s: float = 600) -> dict | None:
    """보안 이벤트를 남기고 화면에 알린다. severity: info | low | medium | high."""
    key = f"{kind}|{title}|{(detail or {}).get('reason', '')}|{(detail or {}).get('key', '')}"
    now = time.time()
    with _lock:
        if now - _recent_keys.get(key, 0) < dedupe_s:
            return None
        _recent_keys[key] = now
        ev = {"ts": round(now), "time": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind,
              "severity": severity, "title": title, "detail": detail or {}}
        with EVENTS_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        os.chmod(EVENTS_FILE, 0o600)
    log.warning("SECURITY [%s] %s %s", severity, title, detail or "")
    events.emit("security", kind="event", event=ev)
    return ev


def recent(hours: float = 24, limit: int = 50) -> list[dict]:
    if not EVENTS_FILE.exists():
        return []
    cutoff = time.time() - hours * 3600
    out: deque = deque(maxlen=limit)
    with EVENTS_FILE.open(encoding="utf-8") as f:
        for line in f:
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if ev.get("ts", 0) >= cutoff:
                out.append(ev)
    return list(out)


# ── 접속 잠금 미들웨어 ──────────────────────────────────────────
def _headers(scope) -> dict[str, str]:
    return {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}


class Guard:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        h = _headers(scope)
        path = scope.get("path", "")
        client = (scope.get("client") or ("?", 0))[0]
        origin = h.get("origin")
        reason = None
        if TAILNET_HOST and h.get("host", "").split(":")[0] == TAILNET_HOST:
            if path not in TAILNET_PATHS:
                reason = f"휴대폰 주소로 허용되지 않은 경로 접근 ({path})"
            elif not h.get("tailscale-user-login"):
                reason = "Tailscale 인증 없이 휴대폰 주소로 접근"
            elif origin and origin != f"https://{TAILNET_HOST}":
                reason = f"허용되지 않은 출처 (Origin: {origin})"
        elif h.get("host", "") not in ALLOWED_HOSTS:
            reason = f"허용되지 않은 Host '{h.get('host', '')}' (DNS 리바인딩 의심)"
        elif scope["type"] == "websocket":
            if origin not in ALLOWED_ORIGINS:
                reason = f"허용되지 않은 출처의 화면 연결 시도 (Origin: {origin or '없음'})"
        elif path.startswith("/mcp"):
            if origin and origin not in ALLOWED_ORIGINS:
                reason = f"웹페이지에서 자비스 도구 서버 접근 시도 (Origin: {origin})"
            else:
                auth = h.get("authorization", "")
                if not hmac.compare_digest(auth, f"Bearer {TOKEN}"):
                    reason = "토큰 없이 자비스 도구 서버(메일·캘린더 등) 접근 시도"
        elif origin and origin not in ALLOWED_ORIGINS and path != "/health":
            reason = f"허용되지 않은 출처의 요청 (Origin: {origin})"

        if reason is None:
            return await self.app(scope, receive, send)

        record("jarvis_blocked", "high" if path.startswith("/mcp") or scope["type"] == "websocket" else "medium",
               "자비스 무단 접근 차단", {"reason": reason, "path": path, "client": client,
                                     "user_agent": h.get("user-agent", "")[:120]}, dedupe_s=60)
        if scope["type"] == "websocket":
            await receive()  # websocket.connect
            await send({"type": "websocket.close", "code": 1008})
            return
        await send({"type": "http.response.start", "status": 403,
                    "headers": [(b"content-type", b"text/plain; charset=utf-8")]})
        await send({"type": "http.response.body", "body": "Forbidden".encode()})
