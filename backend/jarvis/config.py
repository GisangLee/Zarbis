"""경로와 설정값. backend/.env 파일이 있으면 환경변수로 읽는다."""

import os
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parents[1]
load_dotenv(BACKEND_DIR / ".env")

DATA_DIR = BACKEND_DIR / "data"          # 메모리, 메모 등 (개인 데이터)
SECRETS_DIR = BACKEND_DIR / "secrets"    # OAuth 토큰/자격증명
for d in (DATA_DIR, SECRETS_DIR):
    d.mkdir(exist_ok=True)

PORT = int(os.environ.get("JARVIS_PORT", "8765"))
MCP_URL = f"http://127.0.0.1:{PORT}/mcp"

NOTES_DIR = Path(os.environ.get("JARVIS_NOTES_DIR") or DATA_DIR / "notes")  # Obsidian 볼트 경로도 가능
LOCATION = os.environ.get("JARVIS_LOCATION", "서울")

GOOGLE_CREDENTIALS = SECRETS_DIR / "google_credentials.json"
GOOGLE_TOKEN = SECRETS_DIR / "google_token.json"

SPOTIFY_CLIENT_ID = os.environ.get("SPOTIFY_CLIENT_ID", "")
SPOTIFY_CLIENT_SECRET = os.environ.get("SPOTIFY_CLIENT_SECRET", "")
SPOTIFY_REDIRECT_URI = os.environ.get("SPOTIFY_REDIRECT_URI", "http://127.0.0.1:8888/callback")
SPOTIFY_TOKEN = SECRETS_DIR / "spotify_token.json"

SEOUL_API_KEY = os.environ.get("SEOUL_API_KEY", "")  # 서울 열린데이터광장 실시간 지하철 인증키
KAKAO_REST_API_KEY = os.environ.get("KAKAO_REST_API_KEY", "")
ODSAY_API_KEY = os.environ.get("ODSAY_API_KEY") or os.environ.get("ODsay_API_KEY", "")  # 대중교통 길찾기
