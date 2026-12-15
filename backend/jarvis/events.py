"""파이프라인·도구·타이머가 함께 쓰는 상태: 화면 이벤트 송신, 대화 턴 번호, 말하기 잠금."""

import threading
from typing import Callable

_emitter: Callable[..., None] = lambda type_, **data: None

# 사용자가 새로 말할 때마다 1씩 증가. 확인이 필요한 작업은 "다음 턴"에서만 실행되게 하는 데 쓴다.
turn = 0

# 대답·타이머 알림이 동시에 말하지 않도록
speech_lock = threading.RLock()


def set_emitter(fn: Callable[..., None]) -> None:
    global _emitter
    _emitter = fn


def emit(type_: str, **data) -> None:
    _emitter(type_, **data)


def next_turn() -> int:
    global turn
    turn += 1
    return turn
