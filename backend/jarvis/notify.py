"""알림 공통 통로: 집이면 말로(+텔레그램 사본), 외출 중이면 텔레그램으로.

루틴·결제 실패·택배·약 알림·출발 알림 등 '자비스가 먼저 알려 주는' 기능은 모두 이걸 쓴다.
server 가 speak / is_home / push 를 넣어 준다.
"""

from __future__ import annotations

import logging
import threading
from typing import Callable

log = logging.getLogger("jarvis.notify")

speak: Callable[[str], None] | None = None   # Mac 으로 말하기 (대화 중이면 기다렸다가)
is_home: Callable[[], bool] | None = None
push: Callable[[str], bool] | None = None    # 텔레그램 보내기


def deliver(title: str, text: str, *, voice: bool = True, copy_to_telegram: bool = True,
            background: bool = False) -> str:
    """알림 보내기. 반환: 'voice+telegram' 같은 전달 경로.
    voice=False 면 집에 있어도 말하지 않음 (조용한 알림). background=True 면 말하기를 기다리지 않음."""
    home = is_home() if is_home else True
    how = []
    if push and (copy_to_telegram or not home or not voice) and push(f"{title}\n{text}"):
        how.append("telegram")
    if home and voice and speak:
        if background:
            threading.Thread(target=speak, args=(text,), daemon=True).start()
        else:
            speak(text)
        how.append("voice")
    route = "+".join(how) or "none"
    log.info("notify [%s] via %s", title, route)
    return route
