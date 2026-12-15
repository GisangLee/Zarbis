"""화자 인증: 등록된 주인 목소리만 명령으로 받아들인다.

- 모델: 3D-Speaker CAM++ (sherpa-onnx, 28MB, CPU) — 처음 실행 때 자동 다운로드
- 등록: `uv run python -m jarvis.speaker enroll` (run.sh가 등록 안 돼 있으면 자동으로 실행)
- 웨이크워드 구간("헤이 자비스")과 명령 문장을 각각 등록 목소리와 비교해서, 다르면 조용히 무시한다.
- 끄기: .env에 JARVIS_SPEAKER_VERIFY=0
"""

import json
import logging
import os
import sys
import time
import urllib.request

import numpy as np

from .config import DATA_DIR

log = logging.getLogger("jarvis.speaker")

SAMPLE_RATE = 16_000
MODEL_NAME = "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"
MODEL_URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/{MODEL_NAME}"
MODEL_PATH = DATA_DIR / "models" / MODEL_NAME
VOICEPRINT = DATA_DIR / "voiceprint.json"

ENABLED = os.environ.get("JARVIS_SPEAKER_VERIFY", "1") != "0"
# 코사인 유사도 기준. 높을수록 엄격(남 목소리 차단↑, 본인 거부↑)
THRESHOLD = float(os.environ.get("JARVIS_SPEAKER_THRESHOLD", "0.40"))
WAKE_THRESHOLD = float(os.environ.get("JARVIS_SPEAKER_WAKE_THRESHOLD", "0.35"))  # 짧은 "헤이 자비스" 구간용
# 실측(2026-12-13): 등록 목소리 대비 다른 목소리 14종 최고 0.22, 본인 문장끼리 최저 0.43
LEARN_THRESHOLD = 0.55  # 이 이상으로 확실히 본인이면 그 목소리도 학습해서 점점 정확해진다
MAX_LEARNED = 40        # 학습해서 추가로 보관하는 샘플 수 (오래된 것부터 교체, 처음 등록 샘플은 유지)

ENROLL_PHRASES = [
    "헤이 자비스",
    "헤이 자비스",
    "헤이 자비스",
    "오늘 날씨 어때?",
    "내일 오전 열 시에 회의 일정 잡아줘.",
    "아이유 노래 틀어줘.",
    "안 읽은 메일 요약해줘.",
    "강남역까지 차로 얼마나 걸려?",
]


def _download_model() -> None:
    if MODEL_PATH.exists():
        return
    MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    log.info("downloading speaker model…")
    tmp = MODEL_PATH.with_suffix(".part")
    urllib.request.urlretrieve(MODEL_URL, tmp)
    tmp.rename(MODEL_PATH)


class SpeakerVerifier:
    def __init__(self) -> None:
        import sherpa_onnx

        _download_model()
        config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(MODEL_PATH), num_threads=1)
        self.extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)
        self.voiceprint = load_voiceprint()

    @property
    def active(self) -> bool:
        return ENABLED and self.voiceprint is not None

    def embed(self, audio: np.ndarray) -> np.ndarray:
        """float32 [-1, 1], 16kHz 오디오 → 정규화된 임베딩."""
        stream = self.extractor.create_stream()
        stream.accept_waveform(SAMPLE_RATE, audio.astype(np.float32))
        stream.input_finished()
        emb = np.array(self.extractor.compute(stream), dtype=np.float32)
        return emb / (np.linalg.norm(emb) + 1e-9)

    def score(self, audio: np.ndarray) -> float:
        """등록 목소리와의 유사도 (-1~1). 등록 샘플 각각과 비교해 상위 3개 평균."""
        return self._score_emb(self.embed(audio))

    def _score_emb(self, emb: np.ndarray) -> float:
        # 평균 목소리(중심)와의 유사도와, 가장 비슷한 샘플 3개 평균 중 높은 쪽
        sims = np.sort(self.voiceprint @ emb)[::-1]
        center = self.voiceprint.mean(axis=0)
        center /= np.linalg.norm(center) + 1e-9
        return float(max(sims[:3].mean(), center @ emb))

    def verify(self, audio: np.ndarray, wake: bool = False) -> tuple[bool, float]:
        if not ENABLED:
            return True, 1.0
        if self.voiceprint is None:  # 켜져 있는데 등록이 없으면 아무 명령도 받지 않는다
            return False, 0.0
        if len(audio) < SAMPLE_RATE * 0.4:  # 너무 짧으면 판단 불가 → 거부
            return False, 0.0
        emb = self.embed(audio)
        s = self._score_emb(emb)
        if not wake and s >= LEARN_THRESHOLD and len(audio) >= SAMPLE_RATE:
            self._learn(emb)
        return s >= (WAKE_THRESHOLD if wake else THRESHOLD), s

    def _learn(self, emb: np.ndarray) -> None:
        """확실히 본인인 명령 목소리를 등록 샘플에 더한다 (거리·컨디션이 달라도 알아듣게)."""
        try:
            data = json.loads(VOICEPRINT.read_text())
            learned = (data.get("learned", []) + [emb.tolist()])[-MAX_LEARNED:]
            data["learned"] = learned
            VOICEPRINT.write_text(json.dumps(data))
            self.voiceprint = np.array(data["embeddings"] + learned, dtype=np.float32)
        except Exception:
            log.exception("voiceprint learn failed")


def load_voiceprint() -> np.ndarray | None:
    if not VOICEPRINT.exists():
        return None
    data = json.loads(VOICEPRINT.read_text())
    return np.array(data["embeddings"] + data.get("learned", []), dtype=np.float32)


def save_voiceprint(embeddings: list[np.ndarray]) -> None:
    VOICEPRINT.write_text(json.dumps({
        "model": MODEL_NAME,
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "embeddings": [e.tolist() for e in embeddings],
    }))
    os.chmod(VOICEPRINT, 0o600)


def is_enrolled() -> bool:
    return VOICEPRINT.exists()


def enroll() -> None:
    """터미널에서 문장을 하나씩 따라 읽게 해서 목소리를 등록한다."""
    from .mic import Mic

    verifier = SpeakerVerifier()
    print("\n🎙  목소리 등록: 화면에 나오는 문장을 평소 목소리로 읽어 주세요.")
    print("   (조용한 곳에서, 자비스를 부를 때와 같은 거리에서)\n")
    embeddings: list[np.ndarray] = []
    with Mic() as mic:
        for i, phrase in enumerate(ENROLL_PHRASES, 1):
            while True:
                input(f"  [{i}/{len(ENROLL_PHRASES)}] Enter를 누르고 읽으세요 →  \"{phrase}\" ")
                mic.flush()
                audio = mic.record_utterance(start_timeout=6, end_silence=0.8, max_length=8)
                if audio is None or len(audio) < SAMPLE_RATE * 0.6:
                    print("     ✗ 잘 안 들렸어요. 다시 한 번요.")
                    continue
                embeddings.append(verifier.embed(audio))
                print(f"     ✓ ({len(audio) / SAMPLE_RATE:.1f}초)")
                break

    # 샘플 하나씩 빼고 나머지와 비교 = 실제로 말할 때 나올 점수의 근사치
    m = np.array(embeddings)
    loo = []
    for i in range(len(m)):
        sims = np.sort(np.delete(m, i, axis=0) @ m[i])[::-1]
        loo.append(float(sims[:3].mean()))
    save_voiceprint(embeddings)
    print(f"\n✓ 목소리 등록 완료 (본인 점수 최저 {min(loo):.2f} / 평균 {np.mean(loo):.2f}, 기준 {THRESHOLD:.2f})")
    if min(loo) < THRESHOLD + 0.05:
        print("  ⚠ 샘플끼리 차이가 큽니다. 주변 소음이 있었다면 조용한 곳에서 다시 등록해 주세요:")
        print("    cd backend && uv run python -m jarvis.speaker enroll")


def test() -> None:
    """등록된 목소리로 인증이 되는지 말해서 확인한다."""
    from .mic import Mic

    verifier = SpeakerVerifier()
    if not verifier.active:
        print("등록된 목소리가 없습니다. 먼저: uv run python -m jarvis.speaker enroll")
        return
    print(f"아무 말이나 해 보세요 (기준 {THRESHOLD:.2f}). Ctrl+C로 종료.")
    with Mic() as mic:
        while True:
            audio = mic.record_utterance(start_timeout=30)
            if audio is None:
                continue
            ok, s = verifier.verify(audio)
            print(f"  {'✓ 주인 목소리' if ok else '✗ 다른 목소리'}  (유사도 {s:.2f})")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    {"enroll": enroll, "test": test}.get(sys.argv[1] if len(sys.argv) > 1 else "enroll", enroll)()
