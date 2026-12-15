"""되돌리기 어려운 작업(메일 발송, 일정 삭제 등)의 확인 절차.

도구는 바로 실행하지 않고 propose()로 대기 작업을 만든다. 자비스가 내용을 읽어 주고 물어본 뒤,
사용자가 "응"이라고 **다음 턴에** 말해야 confirm_action이 실행된다. 같은 턴 안에서
모델이 혼자 확인해 버리는 것을 서버 쪽에서 막는다 (음성 인식 오류로 잘못 보내는 사고 방지).
"""

import itertools
import time
from typing import Callable

from .. import events
from . import mcp

EXPIRY = 300  # 5분 지나면 대기 작업 폐기

_ids = itertools.count(1)
_pending: dict[str, dict] = {}


def propose(summary: str, action: Callable[[], str]) -> str:
    action_id = f"a{next(_ids)}"
    _pending[action_id] = {"summary": summary, "action": action, "turn": events.turn, "ts": time.time()}
    return (
        f"PENDING (action_id={action_id}). Not done yet. Read this back to the user briefly and ask "
        f"for a yes/no confirmation: {summary}. Only after the user confirms in their next message, "
        f"call confirm_action with action_id={action_id}."
    )


@mcp.tool()
def confirm_action(action_id: str) -> str:
    """Execute an action previously proposed by another tool (e.g. sending an email, deleting an event),
    only after the user explicitly confirmed it in a new message."""
    item = _pending.get(action_id)
    if not item or time.time() - item["ts"] > EXPIRY:
        _pending.pop(action_id, None)
        return "No such pending action (it may have expired). Propose it again."
    if events.turn <= item["turn"]:
        return "Refused: the user has not confirmed yet. Ask the user and wait for their reply."
    del _pending[action_id]
    return item["action"]()


@mcp.tool()
def cancel_action(action_id: str) -> str:
    """Cancel a pending action when the user says no."""
    return "Cancelled." if _pending.pop(action_id, None) else "No such pending action."
