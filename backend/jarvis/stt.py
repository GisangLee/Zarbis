"""faster-whisper 받아쓰기."""

import logging
import os
import re

import numpy as np
from faster_whisper import WhisperModel

log = logging.getLogger("jarvis.stt")

MODEL_SIZE = os.environ.get("JARVIS_WHISPER_MODEL", "small")
LANGUAGE = os.environ.get("JARVIS_LANGUAGE", "ko") or None  # 빈 값이면 자동 감지


# 잡음·무음에서 Whisper가 지어내는 대표적인 문장 (유튜브 자막 학습의 흔적)
HALLUCINATIONS = re.compile(
    r"시청(해)?\s*주셔서\s*감사|구독(과|이랑)?\s*좋아요|좋아요(와|랑)?\s*구독|다음\s*영상에서|"
    r"MBC\s*뉴스|자막\s*제공|thanks?\s+for\s+watching|subscribe",
    re.IGNORECASE,
)


class Transcriber:
    def __init__(self) -> None:
        log.info("loading faster-whisper '%s'...", MODEL_SIZE)
        self.model = WhisperModel(MODEL_SIZE, device="cpu", compute_type="int8")

    def transcribe(self, audio: np.ndarray) -> str:
        segments, _ = self.model.transcribe(audio, language=LANGUAGE, beam_size=5, vad_filter=True,
                                            condition_on_previous_text=False)
        # 말소리가 아닐 확률이 높은 구간은 버린다
        text = "".join(s.text for s in segments if s.no_speech_prob < 0.6).strip()
        if HALLUCINATIONS.search(text):
            log.info("dropped likely hallucination: %r", text)
            return ""
        return text
