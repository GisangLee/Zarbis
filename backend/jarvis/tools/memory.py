"""기억 도구. 저장과 떠올리기는 jarvis/brain.py."""

from .. import brain
from . import mcp


def memory_prompt() -> str:
    return brain.prompt()


@mcp.tool()
def memory_save(fact: str) -> str:
    """Remember a lasting fact about the user (name, preferences, family, routines, important dates).
    Use proactively when the user shares something worth remembering or says 'remember ...'. If it changes something already
    remembered, use memory_update instead."""
    return f"Saved memory #{brain.add(fact)}."


@mcp.tool()
def memory_update(memory_id: int, fact: str) -> str:
    """The fact has changed: store the new one. The old one is kept as history."""
    if not brain.exists(memory_id):
        return "No such memory."
    return f"Updated. New memory #{brain.add(fact, replaces=memory_id)}."


@mcp.tool()
def memory_history(query: str = "") -> list[dict] | str:
    """What JARVIS knows about the owner, including facts that are no longer true, with dates and how each was learned
    ("나에 대해 뭐 알아?", "예전엔 어디 살았지?", "그거 어떻게 알았어?")."""
    return brain.history(query) or "기억하고 있는 게 없어요."


@mcp.tool()
def memory_delete(memory_id: int) -> str:
    """Forget a saved memory and its history (when the user asks to forget it)."""
    return "Deleted." if brain.forget(memory_id) else "No such memory."
