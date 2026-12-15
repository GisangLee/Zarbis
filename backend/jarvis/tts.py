"""답변 음성 출력: 문장 단위로 합성/재생하며, 재생 직전 문장마다 자막 콜백을 호출한다.

기본은 edge-tts(Microsoft 뉴럴 음성, 인터넷 필요). 실패하거나 JARVIS_TTS=system이면
OS 내장 음성(macOS say / Windows SAPI)으로 대체한다.
"""

import asyncio
import io
import logging
import os
import queue
import re
import threading
from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

import av
import edge_tts
import numpy as np
import sounddevice as sd

from .events import speech_lock
from .voice import YES_SIR_WAV, play_wav, speak_system

log = logging.getLogger("jarvis.tts")

ENGINE = os.environ.get("JARVIS_TTS", "edge")  # edge | system
# 자비스 목소리 (여성): 한국어는 SunHi, 영어는 Ava
VOICE_KO = os.environ.get("JARVIS_VOICE_KO", "ko-KR-SunHiNeural")
VOICE_EN = os.environ.get("JARVIS_VOICE_EN", "en-US-AvaNeural")
RATE = os.environ.get("JARVIS_VOICE_RATE", "+5%")
SAMPLE_RATE = 24_000

HANGUL = re.compile(r"[가-힣]")


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?。！？])\s+|\n+", text.strip())
    return [p.strip() for p in parts if p.strip()]


def _voice_for(text: str) -> str:
    return VOICE_KO if HANGUL.search(text) else VOICE_EN


def _decode_mp3(data: bytes) -> np.ndarray:
    resampler = av.AudioResampler(format="flt", layout="mono", rate=SAMPLE_RATE)
    out: list[np.ndarray] = []
    with av.open(io.BytesIO(data)) as container:
        for frame in container.decode(audio=0):
            for f in resampler.resample(frame):
                out.append(f.to_ndarray().reshape(-1))
    return np.concatenate(out) if out else np.zeros(0, np.float32)


def synthesize(text: str) -> np.ndarray:
    async def fetch() -> bytes:
        buf = bytearray()
        async for chunk in edge_tts.Communicate(text, _voice_for(text), rate=RATE).stream():
            if chunk["type"] == "audio":
                buf += chunk["data"]
        return bytes(buf)

    return _trim_silence(_decode_mp3(asyncio.run(fetch())))


def _trim_silence(audio: np.ndarray, threshold: float = 0.01) -> np.ndarray:
    """앞뒤 무음을 잘라 문장 사이가 끊기지 않게 한다 (edge-tts는 끝에 ~0.9초 무음이 붙음)."""
    idx = np.flatnonzero(np.abs(audio) > threshold)
    if not len(idx):
        return audio
    start = max(0, idx[0] - int(0.03 * SAMPLE_RATE))
    end = min(len(audio), idx[-1] + int(0.15 * SAMPLE_RATE))  # 문장 사이 짧은 숨 고르기
    return audio[start:end]


FADE = int(0.004 * SAMPLE_RATE)  # 4ms: 잘린 자리의 "툭" 소리 방지


def _prepare(audio: np.ndarray) -> np.ndarray:
    audio = np.ascontiguousarray(audio, dtype=np.float32).copy()
    if len(audio) > 2 * FADE:
        ramp = np.linspace(0, 1, FADE, dtype=np.float32)
        audio[:FADE] *= ramp
        audio[-FADE:] *= ramp[::-1]
    peak = float(np.abs(audio).max()) if len(audio) else 0.0
    if peak > 0.98:
        audio *= 0.98 / peak
    return audio.reshape(-1, 1)


def _open_output() -> sd.OutputStream:
    """블로킹 쓰기 방식 출력: 파이썬 콜백이 없어서 다른 작업으로 바빠도 소리가 끊기지(지지직) 않는다."""
    stream = sd.OutputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", latency="high")
    stream.start()
    stream.write(np.zeros((int(0.05 * SAMPLE_RATE), 1), np.float32))  # 첫 소리 전에 버퍼를 미리 채움
    return stream


def play(audio: np.ndarray) -> None:
    """짧은 소리 하나를 끝까지 재생 (stop()은 남은 버퍼를 다 재생한 뒤 멈춘다)."""
    stream = _open_output()
    try:
        stream.write(_prepare(audio))
    finally:
        stream.stop()
        stream.close()


SENTENCE_END = re.compile(r"[.!?。！？]+[\"')\]]*(?=\s)|\n")
MAX_PENDING = 140  # 문장부호 없이 이만큼 길어지면 쉼표/공백에서 끊어 먼저 읽는다


class SpeechStream:
    """텍스트를 조각조각 받아(feed) 문장이 완성될 때마다 합성·재생한다. 재생은 별도 스레드에서
    순서대로 하고, 뒤 문장은 앞 문장을 읽는 동안 미리 합성한다. close()는 다 읽을 때까지 기다린다."""

    def __init__(self, on_sentence: Callable[[int, str], None] = lambda i, s: None) -> None:
        self.on_sentence = on_sentence
        self.buf = ""
        self.count = 0
        self.queue: queue.Queue = queue.Queue()
        self.pool = ThreadPoolExecutor(max_workers=3)
        speech_lock.acquire()  # 타이머 알림 등과 겹치지 않게 (close에서 해제)
        self.player = threading.Thread(target=self._play_loop, name="tts-player", daemon=True)
        self.player.start()

    def feed(self, text: str) -> None:
        self.buf += text
        cut = 0
        for m in SENTENCE_END.finditer(self.buf):
            cut = m.end()
        if not cut and len(self.buf) > MAX_PENDING:
            cut = max(self.buf.rfind(", "), self.buf.rfind(" ", 0, MAX_PENDING)) + 1
        if cut:
            for sentence in split_sentences(self.buf[:cut]):
                self._push(sentence)
            self.buf = self.buf[cut:]

    def flush(self) -> None:
        """메시지가 끝났을 때 남은 글자를 한 문장으로 내보낸다."""
        for sentence in split_sentences(self.buf):
            self._push(sentence)
        self.buf = ""

    def close(self) -> None:
        self.flush()
        self.queue.put(None)
        self.player.join()
        self.pool.shutdown(wait=False)
        speech_lock.release()

    def _push(self, sentence: str) -> None:
        fut = self.pool.submit(synthesize, sentence) if ENGINE != "system" else None
        self.queue.put((sentence, fut))

    def _play_loop(self) -> None:
        # 대답 하나 동안 출력 장치를 한 번만 열어 문장을 이어서 쓴다 (문장마다 열고 닫으면 틱 소리)
        out: sd.OutputStream | None = None
        try:
            while (item := self.queue.get()) is not None:
                sentence, fut = item
                try:
                    audio = fut.result(timeout=30) if fut else None
                except Exception as e:  # 오프라인 등 → OS 음성으로 대체
                    log.warning("edge-tts failed (%s); using system voice", e)
                    audio = None
                self.on_sentence(self.count, sentence)  # 자막은 소리가 나는 순간에
                self.count += 1
                if audio is None:
                    speak_system(sentence)
                    continue
                if out is None:
                    out = _open_output()
                out.write(_prepare(audio))  # 버퍼에 자리가 날 때까지 기다렸다 쓴다
        finally:
            if out is not None:
                out.stop()  # 남은 소리를 다 재생하고 닫는다
                out.close()


def speak(text: str, on_sentence: Callable[[int, str], None] = lambda i, s: None) -> None:
    """한 번에 받은 텍스트를 읽는다. 재생이 끝날 때까지 블록."""
    stream = SpeechStream(on_sentence)
    stream.feed(text)
    stream.close()


def _tone(freqs: list[float], dur: float = 0.09, volume: float = 0.18) -> np.ndarray:
    t = np.linspace(0, dur, int(SAMPLE_RATE * dur), endpoint=False)
    env = np.sin(np.pi * t / dur) ** 2  # 부드럽게 켜지고 꺼지게
    return np.concatenate([(np.sin(2 * np.pi * f * t) * env * volume) for f in freqs]).astype(np.float32)


def chime_listen() -> None:
    """듣기 시작 신호음 (짧게 올라가는 두 음)."""
    play(_tone([660, 990]))


@lru_cache
def _yes_sir_audio() -> np.ndarray:
    return synthesize("Yes Sir.")


def prepare_yes_sir() -> None:
    """시작할 때 미리 합성해 두어 호출 즉시 대답하게 한다."""
    if ENGINE != "system" and not YES_SIR_WAV.exists():
        try:
            _yes_sir_audio()
        except Exception as e:
            log.warning("could not pre-synthesize 'Yes Sir' (%s)", e)


def say_yes_sir() -> None:
    """assets/yes_sir.wav → 자비스 목소리(edge-tts) → OS 음성 순으로 시도. 재생이 끝날 때까지 블록."""
    with speech_lock:
        _say_yes_sir()


def _say_yes_sir() -> None:
    if YES_SIR_WAV.exists():
        play_wav(YES_SIR_WAV)
        return
    if ENGINE != "system":
        try:
            play(_yes_sir_audio())
            return
        except Exception as e:
            _yes_sir_audio.cache_clear()
            log.warning("edge-tts failed (%s); using system voice", e)
    speak_system("Yes Sir")
