"""마이크 입력: 웨이크워드 대기 + 발화 녹음(Silero VAD로 말이 끝나는 시점 감지)."""

import logging
import time
from collections import deque

import numpy as np
import openwakeword.utils
import sounddevice as sd
from openwakeword.model import Model
from openwakeword.vad import VAD

log = logging.getLogger("jarvis.mic")

# 화면 시각화용 최근 소리 분석값 (서버가 주기적으로 읽어 보낸다)
meter: dict = {"level": 0.0, "bands": [], "pitch": None, "t": 0.0}
_N_BANDS = 48

SAMPLE_RATE = 16_000
CHUNK = 1280  # 80ms: openWakeWord 권장 프레임 크기
WAKE_MODEL = "hey_jarvis"


class Mic:
    def __init__(self, threshold: float = 0.5) -> None:
        self.threshold = threshold
        openwakeword.utils.download_models([WAKE_MODEL])  # 이미 있으면 건너뜀
        self.wake = Model(wakeword_models=[WAKE_MODEL], inference_framework="onnx")
        self.vad = VAD()
        self.stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16", blocksize=CHUNK)
        self.wake_audio: np.ndarray | None = None  # 방금 감지된 "헤이 자비스" 구간 (화자 인증용)

    def __enter__(self) -> "Mic":
        self.stream.start()
        return self

    def __exit__(self, *_) -> None:
        self.stream.stop()
        self.stream.close()

    def _read(self) -> np.ndarray:
        audio, _ = self.stream.read(CHUNK)
        chunk = np.squeeze(audio)
        _analyze(chunk)
        return chunk

    def flush(self) -> None:
        """처리하는 동안 쌓인 소리(자기 대답 포함)를 버린다."""
        while self.stream.read_available >= CHUNK:
            self.stream.read(CHUNK)
        self.wake.reset()

    def wait_for_wake(self, should_stop) -> float | None:
        recent: deque[np.ndarray] = deque(maxlen=20)  # 최근 1.6초
        while not should_stop():
            chunk = self._read()
            recent.append(chunk)
            score = self.wake.predict(chunk)[WAKE_MODEL]
            if score >= self.threshold:
                self.wake.reset()
                self.wake_audio = np.concatenate(recent).astype(np.float32) / 32768.0
                log.info("wake word detected (score=%.2f)", score)
                return float(score)
        return None

    def record_utterance(
        self,
        start_timeout: float = 5.0,  # 이 시간 안에 말을 시작하지 않으면 취소
        end_silence: float = 1.0,    # 말이 끝난 뒤 이만큼 조용하면 녹음 종료
        max_length: float = 20.0,
        vad_threshold: float = 0.5,
    ) -> np.ndarray | None:
        """float32 [-1, 1] 오디오를 돌려준다. 말이 없으면 None."""
        self.vad.reset_states()
        chunk_sec = CHUNK / SAMPLE_RATE
        frames: list[np.ndarray] = []
        pre_roll: list[np.ndarray] = []  # 말 시작 직전 소리도 살짝 포함
        speaking, silence, waited = False, 0.0, 0.0

        while True:
            chunk = self._read()
            is_speech = self.vad.predict(chunk, frame_size=640) >= vad_threshold
            if not speaking:
                pre_roll = (pre_roll + [chunk])[-4:]
                waited += chunk_sec
                if is_speech:
                    speaking, frames = True, pre_roll[:]
                elif waited >= start_timeout:
                    log.info("no speech after wake word")
                    return None
                continue

            frames.append(chunk)
            silence = 0.0 if is_speech else silence + chunk_sec
            if silence >= end_silence or len(frames) * chunk_sec >= max_length:
                break

        audio = np.concatenate(frames).astype(np.float32) / 32768.0
        log.info("recorded %.1fs", len(audio) / SAMPLE_RATE)
        return audio


_freqs = np.fft.rfftfreq(CHUNK, 1 / SAMPLE_RATE)
_window = np.hanning(CHUNK)
_edges = np.geomspace(50, 7500, _N_BANDS + 1)
_band_idx = [np.where((_freqs >= lo) & (_freqs < hi))[0] for lo, hi in zip(_edges[:-1], _edges[1:])]


def _analyze(chunk: np.ndarray) -> None:
    """음량, 로그 간격 48개 주파수 대역, 가장 강한 음 높이(Hz)."""
    x = chunk.astype(np.float32) / 32768.0
    level = float(np.sqrt(np.mean(x * x)))
    mag = np.abs(np.fft.rfft(x * _window))
    bands = []
    for idx in _band_idx:
        v = mag[idx].max() if len(idx) else (bands[-1] if bands else 0.0)
        bands.append(round(float(np.clip((20 * np.log10(v + 1e-6) + 20) / 60, 0, 1)), 3))
    pitch = None
    if level > 0.01:
        rng = (_freqs >= 80) & (_freqs <= 1100)
        i = int(np.argmax(mag * rng))
        if 0 < i < len(mag) - 1:  # 포물선 보간으로 12.5Hz 간격보다 정밀하게
            a, b, c = mag[i - 1], mag[i], mag[i + 1]
            pitch = round(float((i + 0.5 * (a - c) / (a - 2 * b + c + 1e-9)) * SAMPLE_RATE / CHUNK), 1)
    meter.update(level=round(level, 4), bands=bands, pitch=pitch, t=time.time())
