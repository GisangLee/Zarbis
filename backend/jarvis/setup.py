"""시작 전 점검: claude 설치/로그인 → Google·Spotify 로그인(준비된 경우 브라우저 창) → API 키 상태 표시.

run.sh / run.ps1이 서버 시작 전에 호출한다. 직접 실행: `uv run python -m jarvis.setup`
선택 연결(Google, Spotify, 키)은 없어도 자비스는 실행되고, 해당 기능만 "연결 안 됨"으로 답한다.
"""

from . import claude_cli
from .config import GOOGLE_CREDENTIALS, KAKAO_REST_API_KEY, SEOUL_API_KEY


def _google() -> None:
    from .tools import google
    if google.is_connected():
        print("✓ Google (캘린더·Gmail·할 일) 연결됨")
    elif GOOGLE_CREDENTIALS.exists():
        print("▶ Google 로그인 창을 엽니다...")
        google.login()
        print("✓ Google 연결 완료")
    else:
        print("· Google 미연결 — README의 'Google 연결' 참고 (backend/secrets/google_credentials.json 필요)")


def _spotify() -> None:
    from .tools import spotify
    if spotify.is_connected():
        print("✓ Spotify 로그인됨 (Premium이 없으면 데스크톱 앱 직접 조작 방식으로 동작)")
    elif spotify.is_configured():
        print("▶ Spotify 로그인 창을 엽니다...")
        spotify.login()
        print("✓ Spotify 연결 완료")
    else:
        print("· Spotify Web API 미연결 — 데스크톱 앱 직접 조작 방식으로 동작 (Premium이면 README 참고)")


def _voice() -> None:
    from . import speaker
    if not speaker.ENABLED:
        print("· 목소리 인증 꺼짐 (JARVIS_SPEAKER_VERIFY=0) — 누구 목소리든 명령을 받습니다")
    elif speaker.is_enrolled():
        print("✓ 목소리 인증 켜짐 — 등록된 목소리만 명령을 받습니다")
    else:
        print("▶ 목소리가 등록되지 않았습니다. 지금 등록합니다 (약 1분).")
        speaker.enroll()


def main() -> None:
    claude_cli.main()  # 필수: 실패하면 종료
    _voice()
    for name, step in (("Google", _google), ("Spotify", _spotify)):
        try:
            step()
        except Exception as e:  # 선택 기능이라 실패해도 계속
            print(f"✗ {name} 연결 실패: {e}")
    print("✓ 카카오 (장소·길찾기)" if KAKAO_REST_API_KEY else "· 카카오 키 없음 — 장소 검색·자동차 소요시간 비활성")
    print("✓ 서울 지하철" if SEOUL_API_KEY else "· 서울 지하철 키 없음 — 실시간 도착 정보 비활성")
    print("✓ 웹 검색 · 날씨/미세먼지 · 컴퓨터 제어 · 메모리 · 메모 (설정 불필요)")


if __name__ == "__main__":
    main()
