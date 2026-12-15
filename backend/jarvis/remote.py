"""휴대폰 웹앱의 '누르고 말하기': 녹음(또는 글) → 받아쓰기 → 답 → 자비스 목소리(WAV)로 돌려준다.

Mac 스피커로는 말하지 않는다 (휴대폰에서 재생). 요청은 Tailscale 로 들어온 내 기기의 것만 받는다 (guard).
"""

from __future__ import annotations

import base64
import io
import logging
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import Callable

import numpy as np

log = logging.getLogger("jarvis.remote")

MAX_AUDIO_BYTES = 8 * 1024 * 1024   # 약 2~3분 분량
SESSION_IDLE_S = 300

transcribe: Callable[[np.ndarray], str] | None = None  # server 가 받아쓰기 함수를 넣어 준다

_lock = threading.Lock()
_session: dict = {"id": None, "ts": 0.0}


def _decode(data: bytes, suffix: str) -> np.ndarray:
    from faster_whisper import decode_audio  # PyAV: webm/opus, mp4/aac, ogg 모두
    tmp = Path(tempfile.mkstemp(suffix=suffix, prefix="jarvis-phone-")[1])
    try:
        tmp.write_bytes(data)
        return decode_audio(str(tmp), sampling_rate=16000)
    finally:
        tmp.unlink(missing_ok=True)


def _wav_b64(text: str) -> str:
    from . import tts
    audio = tts.synthesize(text)
    if audio is None or len(audio) == 0:
        return ""
    pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(tts.SAMPLE_RATE)
        w.writeframes(pcm.tobytes())
    return base64.b64encode(buf.getvalue()).decode()


def _answer(text: str, on_tool: Callable[[str], None]) -> str:
    from . import claude_cli, events, fastpath, telegram, usage
    events.next_turn()  # "응/아니" 확인은 다음 요청에서만
    quick = fastpath.handle(text)
    if quick:
        return quick
    sid = _session["id"] if time.time() - _session["ts"] < SESSION_IDLE_S else None
    question = "[휴대폰 웹앱에서 말함: 답은 휴대폰에서 자비스 목소리로 재생됨]\n" + text
    try:
        answer, sid = claude_cli.ask(question, session_id=sid, via="phone", on_tool=on_tool, late=telegram.send)
    except claude_cli.ClaudeLimited as e:
        return fastpath.limited_reply(usage._when(e.until) if e.until else "잠시 뒤")
    except claude_cli.ClaudeError as e:
        return f"답변을 가져오지 못했어요. {str(e)[:120]}"
    _session.update(id=sid, ts=time.time())
    return answer.strip() or "처리했어요."


def handle(audio: bytes | None = None, mime: str = "", text: str = "", voice: bool = True) -> dict:
    """반환: {heard, answer, tools, audio_wav_b64, ms}."""
    t0 = time.time()
    if audio:
        if len(audio) > MAX_AUDIO_BYTES:
            return {"error": "녹음이 너무 길어요."}
        if transcribe is None:
            return {"error": "자비스가 아직 켜지는 중이에요."}
        suffix = ".mp4" if "mp4" in mime else ".ogg" if "ogg" in mime else ".webm"
        try:
            text = transcribe(_decode(audio, suffix)).strip()
        except Exception as e:
            log.warning("decode/transcribe failed: %s", str(e)[:200])
            return {"error": "녹음을 알아듣지 못했어요."}
        if not text:
            return {"heard": "", "answer": "", "error": "말소리가 들리지 않았어요."}
    text = (text or "").strip()[:1000]
    if not text:
        return {"error": "내용이 비어 있어요."}
    log.info("phone heard: %r", text[:200])
    tools: list[str] = []
    with _lock:  # 한 번에 하나씩
        answer = _answer(text, lambda n: tools.append(n.split("__")[-1]))
    log.info("phone answer: %r", answer[:200])
    out = {"heard": text, "answer": answer, "tools": tools}
    if voice and answer:
        try:
            out["audio_wav_b64"] = _wav_b64(answer)
        except Exception as e:
            log.warning("tts failed: %s", str(e)[:200])
    out["ms"] = int((time.time() - t0) * 1000)
    return out
