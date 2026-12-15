"""OS 내장 음성/재생: wav 재생과 TTS 대체용(오프라인). macOS·Windows·Linux 공용. 자비스 목소리는 여성."""

import logging
import platform
import re
import shutil
import subprocess
from pathlib import Path

log = logging.getLogger("jarvis.voice")

ASSETS_DIR = Path(__file__).resolve().parents[2] / "assets"
YES_SIR_WAV = ASSETS_DIR / "yes_sir.wav"  # 있으면 "Yes Sir" 대신 이 파일을 재생
MAC_VOICE_EN = "Samantha"  # macOS 영어 여성
MAC_VOICE_KO = "Yuna"      # macOS 한국어 여성
SYSTEM = platform.system()
HANGUL = re.compile(r"[가-힣]")


def play_wav(path: Path) -> None:
    if SYSTEM == "Darwin":
        subprocess.run(["afplay", str(path)], check=False)
    elif SYSTEM == "Windows":
        import winsound
        winsound.PlaySound(str(path), winsound.SND_FILENAME)
    else:
        player = shutil.which("paplay") or shutil.which("aplay")
        if player:
            subprocess.run([player, str(path)], check=False)


def speak_system(text: str) -> None:
    """OS 내장 여성 음성으로 읽는다 (블록)."""
    if SYSTEM == "Darwin":
        voice = MAC_VOICE_KO if HANGUL.search(text) else MAC_VOICE_EN
        subprocess.run(["say", "-v", voice, text], check=False)
    elif SYSTEM == "Windows":
        # 텍스트는 stdin으로 넘겨 따옴표/한글 이스케이프 문제를 피한다.
        ps = ("[Console]::InputEncoding = [Text.Encoding]::UTF8; "
              "Add-Type -AssemblyName System.Speech; "
              "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
              "try { $s.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::Female) } catch {}; "
              "$s.Speak([Console]::In.ReadToEnd())")
        subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                       input=text.encode("utf-8"), check=False)
    elif shutil.which("espeak"):
        subprocess.run(["espeak", "-v", "en+f3", text], check=False)
