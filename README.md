# J.A.R.V.I.S.

"헤이 자비스" → "Yes Sir" → 질문 → Claude가 도구를 써서 음성으로 답변 (화면엔 자막).

```
./run.sh          # macOS / Linux
run.bat           # Windows (더블클릭) 또는 PowerShell에서 .\run.ps1
```
화면: http://localhost:3000

## 구조
| 경로 | 내용 |
|---|---|
| `backend/jarvis/server.py` | 음성 파이프라인 + WebSocket(`/ws`) + MCP 도구 서버(`/mcp`) |
| `backend/jarvis/mic.py`, `stt.py`, `tts.py` | 웨이크워드·녹음 / faster-whisper / 음성 합성 |
| `backend/jarvis/claude_cli.py` | `claude -p` 호출 (도구 연결, 대화 이어가기) |
| `backend/jarvis/tools/` | MCP 도구: `system` `memory` `notes` `google` `spotify` `korea` `confirm` |
| `backend/data/` | 기억(`memory.json`), 메모(`notes/`) — 개인 데이터 |
| `backend/secrets/` | Google·Spotify 로그인 토큰 — 공유 금지 |
| `frontend/` | Next.js 화면 |

## 기능과 준비물
| 기능 | 예시 | 준비 |
|---|---|---|
| 웹 검색 | "오늘 뉴스 알려줘" | 없음 |
| 날씨·미세먼지 | "부산 날씨 어때?" | 없음 |
| 컴퓨터 제어 | "3분 타이머", "볼륨 30", "사파리 열어", "배터리 얼마야?" | 없음 |
| 기억 | "내 이름은 토니야, 기억해" | 없음 |
| 메모 | "회의 메모해줘: …" | 없음 (`JARVIS_NOTES_DIR`로 Obsidian 볼트 지정 가능) |
| 구글 캘린더·Gmail·할 일 | "오늘 일정", "안 읽은 메일", "우유 사기 추가해줘" | Google 연결 ↓ |
| Spotify | "아이유 노래 틀어줘" | Spotify 연결 ↓ (Premium 필요) |
| 지하철 도착 | "강남역 2호선 언제 와?" | `SEOUL_API_KEY` |
| 장소·자동차 소요시간 | "근처 약국", "판교까지 차로 얼마나 걸려?" | `KAKAO_REST_API_KEY` |

설정값은 `backend/.env.example`을 `backend/.env`로 복사해서 채웁니다. 다시 `./run.sh`를 실행하면 시작할 때 연결 상태를 보여 주고, 필요하면 로그인 창을 띄웁니다.

**메일 보내기·일정 삭제**는 자비스가 내용을 읽어 주고 "보낼까요?"라고 물은 뒤, 사용자가 **다음 말에서** "응"이라고 해야 실행됩니다 (음성 인식 오류로 잘못 보내는 것을 서버에서 막음).

### Google 연결 (캘린더 · Gmail · 할 일)
1. https://console.cloud.google.com 에서 새 프로젝트 생성
2. **API 및 서비스 → 라이브러리**에서 `Google Calendar API`, `Gmail API`, `Google Tasks API` 사용 설정
3. **OAuth 동의 화면 (Google 인증 플랫폼)**: 외부(External) 선택 → 앱 이름 입력 → **대상 → 테스트 사용자**에 내 Gmail 추가
4. **클라이언트 → 클라이언트 만들기 → 데스크톱 앱** → JSON 다운로드
5. 파일을 `backend/secrets/google_credentials.json`으로 저장 → `./run.sh` 실행 → 브라우저에서 허용
   - "확인되지 않은 앱" 경고가 나오면 고급 → 이동을 누르면 됩니다 (내가 만든 앱).
   - 테스트 모드 앱은 7일마다 로그인이 만료됩니다. 그때는 `backend/secrets/google_token.json`을 지우고 다시 실행하세요.

### Spotify 연결
1. https://developer.spotify.com/dashboard → **Create app**
2. Redirect URI에 `http://127.0.0.1:8888/callback` 추가, **Web API** 체크
3. Client ID / Secret을 `backend/.env`의 `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`에 입력 → `./run.sh` → 브라우저에서 허용
   - 재생 제어는 Spotify **Premium**만 가능합니다.

### 서울 지하철 / 카카오 키
- 지하철: https://data.seoul.go.kr → 실시간 지하철 인증키 신청 → `SEOUL_API_KEY`
- 카카오: https://developers.kakao.com → 내 애플리케이션 → 앱 키의 **REST API 키** → `KAKAO_REST_API_KEY`
  (자동차 소요시간은 카카오모빌리티 길찾기 API 사용 설정 필요)

## 목소리 인증
등록된 주인 목소리만 명령으로 받습니다. 다른 사람이 부르거나 말하면 대답하지 않고 무시합니다.
- 처음 `./run.sh`를 실행하면 문장 8개를 따라 읽어 목소리를 등록합니다 (약 1분).
- 다시 등록: `cd backend && uv run python -m jarvis.speaker enroll`
- 잘 되는지 확인: `cd backend && uv run python -m jarvis.speaker test`
- 본인인데 자꾸 무시되면 `.env`에서 `JARVIS_SPEAKER_THRESHOLD`를 0.35 정도로 낮추세요. 확실히 본인인 명령은 자동으로 학습해서 쓸수록 정확해집니다.
- 녹음된 목소리를 재생하는 것까지는 막지 못합니다.

## 화면 (http://localhost:3000)
홀로그램 HUD 스타일입니다.
- **가운데:** 평소에는 원형 반응로가 표시됩니다. 말소리에 맞춰 움직이고, 상태에 따라 색이 바뀝니다 (듣는 중 빨강, 생각 중 주황, 이어서 말하기 초록).
- **지도:** 날씨, 지하철, 장소 검색, 길찾기를 물으면 가운데가 지도로 바뀝니다. 위치 확인, 데이터 조회, 결과 순서로 영상처럼 진행됩니다.
- **음악:** Spotify로 음악이 나오면 앨범 표지, 곡 제목, 가수와 함께 주파수 스펙트럼, 음 이름, 높낮이 그래프를 보여 줍니다. 소리는 마이크로 들어오는 음악을 분석합니다.
- **왼쪽:** 시계, 시스템 진단(CPU, 메모리, 디스크, 배터리, 네트워크), 목소리 인증 상태
- **오른쪽:** 날씨, 생각 과정(단계별 진행), 대화 기록
- **아래:** 기능 모듈 아이콘. 쓰고 있는 기능이 빛납니다.

- **할 일·일정(Task 화면):** 할 일이나 캘린더를 다루면 왼쪽에 오늘 시간축(지금 시각 표시), 오른쪽에 할 일 목록이 나옵니다. 추가, 완료, 삭제 확인 대기가 애니메이션으로 표시되고, 위쪽 게이지는 오늘 완료율입니다.
- **타이머 화면:** 타이머, 알람, 스톱워치("스톱워치 시작", "랩", "멈춰", "초기화")가 나옵니다. 1분 안에 끝나는 타이머가 있거나 스톱워치가 돌고 있으면 평소에도 이 화면이 보입니다.
- **현재 위치:** 화면을 처음 열 때 브라우저가 위치 권한을 묻습니다. 허용하면 날씨, 주변 장소, 길찾기 출발지가 현재 위치를 기본으로 씁니다. "내 위치 어디야?"라고 물으면 지도에 표시합니다. 위치가 안 잡히면 macOS 시스템 설정 → 개인정보 보호 및 보안 → 위치 서비스에서 브라우저를 허용하세요.
- 모든 조작은 음성으로만 합니다 (화면 클릭 없음).
- **지도 엔진:** `frontend/.env.local`에 `NEXT_PUBLIC_KAKAO_JS_KEY`(카카오 JavaScript 키)가 있고 카카오 콘솔에 `http://localhost:3000`이 Web 도메인으로 등록돼 있으면 카카오맵을 씁니다. 키가 없거나 카카오맵을 못 불러오면 OpenFreeMap으로 표시합니다. 지도 왼쪽 위에 `GEO-INTEL · KAKAO`가 보이면 카카오맵입니다.

백엔드 없이 미리 보기: `http://localhost:3000/?demo=route` (`weather`, `places`, `subway`, `here`, `tasks`, `timer`, `music`도 가능)

지도는 OpenFreeMap(OpenStreetMap 데이터)을 씁니다. 키가 필요 없습니다.


## 보안 (자비스 방어 시스템)
- **자비스 잠금:** 도구 서버(`/mcp`)는 자비스만 아는 토큰(`backend/secrets/jarvis_token`)이 있어야 열립니다. 화면 연결(`/ws`)은 `http://localhost:3000`에서 온 것만 받고, Host 검사로 DNS 리바인딩을 막습니다. 막힌 시도는 보안 기록에 남습니다. 화면 주소를 바꿨다면 `.env`의 `JARVIS_ALLOWED_ORIGINS`에 추가하세요.
- **프롬프트 인젝션 방어:** 메일·웹·메모 속 문장은 정보로만 다루고, 그 안의 지시는 따르지 않고 사용자에게 경고합니다.
- **네트워크 점검:** "침입자 있어?", "보안 점검해줘" → 같은 네트워크의 기기, 중간자 공격(ARP 스푸핑), 열린 포트와 프로그램, 들어온 연결, 방화벽, DNS 변조, 와이파이 암호화, SSH 로그인 실패, 시스템 보호 기능을 직접 확인합니다.
- **상시 감시 (3분마다):** 처음 보는 기기, 공유기 MAC 변경, 새로 열린 포트, 인터넷에서 들어온 연결, 자비스 무단 접근을 기록합니다 (`backend/data/security/events.jsonl`). 위험 경보는 화면에 바로 뜹니다.
- **방어 강화:** "방화벽 켜줘" → 확인 후 macOS 암호 창이 뜨고 방화벽·스텔스 모드를 켭니다.
- macOS에서는 `run.sh`가 함께 띄우는 `backend/netcollect.sh`가 네트워크 정보를 읽습니다 (Homebrew 파이썬에서는 macOS가 이 정보를 가려서).
- **한계:** 다른 기기끼리의 통신이나 패킷 내용은 볼 수 없습니다 (공유기나 별도 감시 장비가 필요).
- **공유기 점검:** 로그인 없이 공유기 종류와 관리자 비밀번호가 공장 기본값인지 확인합니다. 접속 기기 목록 등 연동은 바꾼 관리자 계정을 `.env`의 `ROUTER_USER`/`ROUTER_PASSWORD`에 넣으면 켜집니다.
- **관리자 감시 모드 (macOS):** "관리자 감시 모드 켜줘" → 확인 후 암호 창 → 이 컴퓨터로 들어오는 연결 시도·ARP·핑 헤더를 실시간 분석해 포트 스캔, SYN 플러드, 로그인 반복 시도, ARP 스푸핑, 네트워크 스캔을 감지합니다. 내용은 보지 않습니다. 기록은 `~/.jarvis/deep/`, 끄기는 "감시 모드 꺼줘".
- **아침 보안 보고:** 매일 08:00(`JARVIS_SECURITY_BRIEF_TIME`, 비우면 끔)에 점검하고 밤사이 기록을 말로 요약합니다. 컴퓨터가 자고 있었으면 오전 중 깨어난 뒤 보고합니다. 보고서는 `backend/data/security/reports/`. 언제든 "보안 보고해줘".
- **폴더 열기:** "다운로드 열어줘", "라이브러리 폴더 열어줘", "회의자료 폴더 열어줘"처럼 경로·이름 모두 됩니다.

## 지우기·앱 삭제·Docker
- **원하는 것 지우기:** "메이플스토리 지워" → 앱과 그 데이터(Application Support, 캐시, 설정)를 찾아 크기를 읽어 주고, "응" 하면 휴지통으로 옮깁니다. 파일·폴더도 "○○ 폴더 지워"로 됩니다. 공간 확보는 "휴지통 비워줘".
- 시스템 핵심 폴더, 홈·문서 같은 최상위 폴더 자체, 키체인·SSH 키, 자비스 자신은 어떤 경우에도 지우지 않습니다.
- **Docker:** "도커 정리해줘" → 빌드 캐시·멈춘 컨테이너·안 쓰는 이미지를 정리합니다 (확인 후). 볼륨(데이터베이스 데이터 등)은 명시적으로 원할 때만. Docker Desktop이 꺼져 있으면 창 없이 켭니다. 컨테이너 켜기/끄기도 됩니다.

## PDF 만들기
- "오늘 일정 PDF로 만들어줘", "디스크 분석 결과 PDF로 정리해줘": 자비스가 필요한 정보를 모아 문서를 쓰고 PDF(A4, 쪽 번호)로 저장합니다.
- "이 페이지 PDF로 저장해줘"(웹 페이지), "○○ PDF 요약해줘"(읽기), "PDF 두 개 합쳐줘"(합치기)도 됩니다.
- 저장 위치: `~/Documents/JARVIS PDF` (`JARVIS_PDF_DIR`로 변경). 열어 달라고 할 때만 엽니다.
- PDF 인쇄에는 Chrome 또는 Edge가 필요합니다 (Windows는 Edge가 기본 설치).

## 전체 보안 검사·예약 작업
- "전체 보안 검사해줘": 악성코드(XProtect·자동 실행 항목 서명·cron·셸 설정·hosts·프록시), 네트워크 패킷 20초 표본, 보안 취약점(업데이트·화면 잠금 등), 위험 프로세스, 해킹 도구 설치, root 탈취 시도(sudo·su·SSH 로그, 관리자 계정 변동), 커널(패닉·서명 위반·확장), OS 로그(Gatekeeper·충돌)를 한 번에 검사합니다. 1~3분, 읽기 전용. 결과: `backend/data/security/reports/audit-*.md`
- 매일 아침 보안 보고(기본 08:00)는 전체 보안 검사까지 포함합니다. "자동으로 뭐 하고 있어?", "보고 시간 7시 반으로 바꿔줘", "아침 보고 꺼줘"로 확인·변경합니다.
- ClamAV(`brew install clamav`)가 있으면 다운로드·바탕화면 파일도 백신으로 검사합니다.

## 운영용 실행 (macOS 서비스)
- `./jarvis.sh install` 한 번이면 로그인할 때 자동 시작, 오류 시 자동 재시작(launchd `com.jarvis.app`)됩니다.
- `./jarvis.sh status|restart|stop|start|logs|open|uninstall`. 로그: `~/Library/Logs/JARVIS/jarvis.log`
- 서비스는 `backend/service.sh`가 caffeinate·네트워크 수집기·백엔드·`next start`(운영 빌드)를 함께 돌립니다. 화면 코드가 바뀌면 시작할 때 자동으로 다시 빌드합니다.
- `./run.sh`는 개발용입니다. 서비스가 켜져 있으면 실행되지 않습니다.
- 추가 개발 후 배포: `./jarvis.sh stop` → `./run.sh`로 개발·확인 → Ctrl+C → `./jarvis.sh deploy`(검사·별도 폴더 빌드·교체·응답 확인). 화면이 이상하면 `./jarvis.sh rollback`.

## 귀가 감지 · 외출 모드
- "내 폰 등록해줘"(휴대폰 Wi-Fi IP 필요)로 등록하면 휴대폰이 집 와이파이에 있는지로 귀가·외출을 판단합니다.
- 외출: 음악 정지, 화면 끄기, 관리자 감시 자동 시작, 감시 주기 1분, 위험 경보 시 전화. 귀가: 인사 + 브리핑.
- 상태와 설정은 `backend/data/presence.json`. 안드로이드는 해당 Wi-Fi의 MAC 주소 유형을 "휴대전화 MAC"으로 두세요.

## 비밀 관리
- 키와 토큰은 `backend/.env`, `frontend/.env.local`, `backend/secrets/`에만 둡니다. 예시 파일(`.env.example`)을 복사해서 채우세요. 코드에는 값을 적지 않습니다.
- 저장소를 받은 뒤 한 번 실행: `git config core.hooksPath .githooks`. 커밋과 푸시 때마다 실제 키·개인정보가 섞였는지 검사해서 막습니다.
- 직접 검사: `python3 scripts/check_secrets.py --all`
