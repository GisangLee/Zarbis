#!/bin/bash
# 운영용 자비스: launchd(~/Library/LaunchAgents/com.jarvis.app.plist)가 로그인할 때 실행한다.
# 백엔드·화면·네트워크 수집기·잠자기 방지를 함께 띄우고, 하나라도 죽으면 전부 정리하고 끝낸다
# → launchd가 몇 초 뒤 다시 실행한다 (자동 복구). 관리: 프로젝트 폴더의 ./jarvis.sh
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
export PATH="$HOME/.local/bin:$HOME/.bun/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export JARVIS_SERVICE=1
export JARVIS_OPEN_HUD="${JARVIS_OPEN_HUD:-1}"
cd "$ROOT" || exit 1
LOG="$HOME/Library/Logs/JARVIS/jarvis.log"
# 기록 파일이 20MB를 넘으면 앞부분을 버린다
[ -f "$LOG" ] && [ "$(stat -f%z "$LOG")" -gt 20000000 ] && tail -c 2000000 "$LOG" > "$LOG.tmp" && cat "$LOG.tmp" > "$LOG" && rm -f "$LOG.tmp"
echo "=== $(date '+%F %T') JARVIS 시작 ==="

pids=()
cleanup() { launchctl bootout "gui/$(id -u)/com.jarvis.netcollect" 2>/dev/null; kill "${pids[@]}" 2>/dev/null; sleep 1; kill -9 "${pids[@]}" 2>/dev/null; }
trap cleanup EXIT
trap 'exit 0' TERM INT

# 화면: 빌드가 없거나 소스가 더 새로우면 다시 빌드 (코드 수정 후 ./jarvis.sh restart 만 하면 됨)
if [ ! -f frontend/.next/BUILD_ID ] || [ -n "$(find frontend/app frontend/public frontend/package.json frontend/next.config.ts frontend/bun.lockb -newer frontend/.next/BUILD_ID -print -quit 2>/dev/null)" ]; then
  echo "화면 빌드 중..."
  (cd frontend && bun run build) || { echo "화면 빌드 실패"; sleep 30; exit 1; }
fi

/usr/bin/caffeinate -i -s -w $$ &   # 전원 연결 중에는 잠들지 않게 (뚜껑을 닫으면 잠듦)
pids+=($!)
# 보안 감시·귀가 감지용 네트워크 정보 수집기.
# JARVIS.app의 자식으로 돌리면 macOS가 arp/netstat 결과를 비워 버려서, 문서 폴더 밖에 복사해 별도 launchd 작업으로 띄운다.
start_collector() {
  local home="$HOME/.jarvis" plist="$HOME/.jarvis/com.jarvis.netcollect.plist"
  mkdir -p "$home" && chmod 700 "$home"
  cp backend/netcollect.sh "$home/netcollect.sh"
  cat > "$plist" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.jarvis.netcollect</string>
  <key>ProgramArguments</key><array><string>/bin/bash</string><string>$home/netcollect.sh</string><string>$$</string></array>
  <key>RunAtLoad</key><true/>
</dict></plist>
PL
  launchctl bootout "gui/$(id -u)/com.jarvis.netcollect" 2>/dev/null
  launchctl bootstrap "gui/$(id -u)" "$plist"
}
# 휴대폰 점검용 adb 서버: 같은 이유로 JARVIS.app 밖의 launchd 작업으로 띄운다 (자비스는 127.0.0.1:5037로 말만 건다).
start_adb() {
  [ -x /opt/homebrew/bin/adb ] || return 0
  local plist="$HOME/.jarvis/com.jarvis.adb.plist"
  cat > "$plist" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.jarvis.adb</string>
  <key>ProgramArguments</key><array><string>/opt/homebrew/bin/adb</string><string>nodaemon</string><string>server</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardErrorPath</key><string>$HOME/Library/Logs/JARVIS/adb.log</string>
</dict></plist>
PL
  launchctl bootout "gui/$(id -u)/com.jarvis.adb" 2>/dev/null; launchctl bootstrap "gui/$(id -u)" "$plist"
}
collector_alive() { local p; p=$(cat "$HOME/.jarvis/snap/collector.pid" 2>/dev/null) && kill -0 "$p" 2>/dev/null; }
# 예비 두뇌(Ollama): 꺼져 있으면 창 없이 백그라운드로 켠다 (Claude 한도 중에 씀)
if [ -d /Applications/Ollama.app ] && ! /usr/bin/nc -z 127.0.0.1 11434 2>/dev/null; then
    /usr/bin/open -g -j -a /Applications/Ollama.app || true
fi
start_collector
start_adb
(cd backend && exec uv run uvicorn jarvis.server:app --host 127.0.0.1 --port 8765) &
pids+=($!)
(cd frontend && exec bun run start) &
pids+=($!)

# 하나라도 끝나면 전부 정리하고 종료 → launchd가 재시작
n=0
while true; do
  n=$((n + 1))
  if [ $((n % 12)) -eq 0 ] && ! collector_alive; then
    echo "=== $(date '+%F %T') 네트워크 수집기 재시작 ==="; start_collector
  fi
  for p in "${pids[@]}"; do
    if ! kill -0 "$p" 2>/dev/null; then
      echo "=== $(date '+%F %T') 프로세스 $p 종료 → 재시작 ==="
      exit 1
    fi
  done
  sleep 5
done
