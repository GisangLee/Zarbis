#!/usr/bin/env bash
# macOS / Linux: 백엔드(8765)와 프론트엔드(3000)를 함께 실행. Ctrl+C로 모두 종료.
cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:$PATH"  # claude 기본 설치 위치

if [ "$(uname)" = "Darwin" ] && launchctl print "gui/$(id -u)/com.jarvis.app" >/dev/null 2>&1; then
  echo "운영용 자비스(서비스)가 켜져 있어요. 개발 모드로 실행하려면 먼저: ./jarvis.sh stop"
  exit 1
fi

busy=0
for port in 8765 3000; do
  pid=$(lsof -nP -tiTCP:$port -sTCP:LISTEN 2>/dev/null | head -1)
  if [ -n "$pid" ]; then
    echo "⚠️  포트 $port 사용 중 (PID $pid: $(ps -o comm= -p "$pid"))"
    busy=1
  fi
done
if [ "$busy" = 1 ]; then
  echo "이미 JARVIS가 실행 중일 수 있습니다. 종료하려면: kill <PID>"
  exit 1
fi

# claude 설치·로그인 + Google/Spotify 연결 점검 (필요하면 로그인 창을 띄움)
(cd backend && uv run python -m jarvis.setup) || exit 1

if command -v bun >/dev/null; then FRONT="bun run dev"; else FRONT="npm run dev"; fi
[ -d frontend/node_modules ] || (cd frontend && ${FRONT%% *} install)

trap '[ "$(uname)" = "Darwin" ] && launchctl remove com.jarvis.netcollect 2>/dev/null; kill 0' EXIT
(cd backend && uv run uvicorn jarvis.server:app --host 127.0.0.1 --port 8765) &
(cd frontend && $FRONT) &
# 보안 감시용 네트워크 정보 수집기. 터미널/IDE 아래에서 돌리면 그 앱에 '로컬 네트워크' 권한이 없을 때
# macOS가 결과를 비워 버린다 → launchd가 직접 실행하게 맡긴다.
if [ "$(uname)" = "Darwin" ]; then
  launchctl remove com.jarvis.netcollect 2>/dev/null
  mkdir -p "$HOME/.jarvis" && chmod 700 "$HOME/.jarvis" && cp backend/netcollect.sh "$HOME/.jarvis/netcollect.sh"
  launchctl submit -l com.jarvis.netcollect -- /bin/bash "$HOME/.jarvis/netcollect.sh" "$$"
fi
wait
