"""장기 기억: 사용자에 대한 사실을 data/memory.json에 저장. 저장된 기억은 매 질문의 시스템 프롬프트에 들어간다."""

import json
import threading
import time

from ..config import DATA_DIR
from . import mcp

PATH = DATA_DIR / "memory.json"
_lock = threading.Lock()


def _load() -> list[dict]:
    if not PATH.exists():
        return []
    return json.loads(PATH.read_text(encoding="utf-8"))


def _save(items: list[dict]) -> None:
    PATH.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


def memory_prompt() -> str:
    items = _load()
    if not items:
        return "No saved memories yet."
    return "\n".join(f"- [{m['id']}] {m['text']}" for m in items)


@mcp.tool()
def memory_save(fact: str) -> str:
    """Remember a lasting fact about the user (name, preferences, family, routines, important dates).
    Use proactively when the user shares something worth remembering or says 'remember ...'."""
    with _lock:
        items = _load()
        next_id = max((m["id"] for m in items), default=0) + 1
        items.append({"id": next_id, "text": fact, "saved": time.strftime("%Y-%m-%d")})
        _save(items)
    return f"Saved memory #{next_id}."


@mcp.tool()
def memory_update(memory_id: int, fact: str) -> str:
    """Replace a saved memory when the fact has changed."""
    with _lock:
        items = _load()
        for m in items:
            if m["id"] == memory_id:
                m["text"], m["saved"] = fact, time.strftime("%Y-%m-%d")
                _save(items)
                return "Updated."
    return "No such memory."


@mcp.tool()
def memory_delete(memory_id: int) -> str:
    """Forget a saved memory (when the user asks to forget it)."""
    with _lock:
        items = _load()
        kept = [m for m in items if m["id"] != memory_id]
        _save(kept)
    return "Deleted." if len(kept) < len(items) else "No such memory."
