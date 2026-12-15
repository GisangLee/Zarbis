#!/bin/bash
# 운영용 자비스 관리 (macOS). 로그인하면 자동으로 켜지고, 죽으면 자동으로 다시 켜진다.
#   ./jarvis.sh install    설치하고 켜기 (로그인할 때마다 자동 실행)
#   ./jarvis.sh deploy     개발한 코드를 검사·빌드한 뒤 운영에 반영 (문제 있으면 운영은 그대로)
#   ./jarvis.sh restart    다시 켜기 (코드를 고친 뒤. 화면은 바뀐 게 있으면 자동으로 다시 빌드)
#   ./jarvis.sh stop       끄기 (다음 로그인 때는 다시 켜짐)   / start  다시 켜기
#   ./jarvis.sh status     상태     / logs  실시간 기록     / open  화면 열기
#   ./jarvis.sh uninstall  자동 실행 해제
set -e
cd "$(dirname "$0")"
ROOT="$PWD"
LABEL="com.jarvis.app"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOGDIR="$HOME/Library/Logs/JARVIS"
LOG="$LOGDIR/jarvis.log"
DOMAIN="gui/$(id -u)"
export PATH="$HOME/.local/bin:$HOME/.bun/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"

loaded() { launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; }

ports_busy_by_others() {
  for port in 8765 3000; do
    pid=$(lsof -nP -tiTCP:$port -sTCP:LISTEN 2>/dev/null | head -1)
    if [ -n "$pid" ] && ! loaded; then
      echo "⚠️  포트 $port 를 다른 프로그램이 쓰고 있어요 (PID $pid: $(ps -o comm= -p "$pid"))."
      echo "   개발용 ./run.sh 가 켜져 있다면 그 터미널에서 Ctrl+C 로 먼저 끄세요."
      return 0
    fi
  done
  return 1
}

APP="$HOME/Applications/JARVIS.app"
BIN="$APP/Contents/MacOS/JARVIS"

# macOS는 문서 폴더·마이크·로컬 네트워크 접근을 "앱" 단위로 허락한다.
# 그냥 bash로 띄우면 문서 폴더를 못 읽으므로, 작은 JARVIS.app이 service.sh를 띄우게 한다.
# (다시 만들면 서명이 바뀌어 권한을 다시 물으므로, 실행기 코드가 바뀔 때만 만든다)
build_app() {
  if [ -x "$BIN" ] && [ "$APP/Contents/Resources/root" -nt backend/launcher/main.c ] \
     && [ "$(cat "$APP/Contents/Resources/root")" = "$ROOT" ]; then return 0; fi
  echo "▶ JARVIS.app 만들기"
  rm -rf "$APP"; mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
  # Xcode 라이선스 동의 없이도 되도록 Command Line Tools 컴파일러를 먼저 쓴다
  if [ -x /Library/Developer/CommandLineTools/usr/bin/clang ]; then
    DEVELOPER_DIR=/Library/Developer/CommandLineTools clang -O2 -o "$BIN" backend/launcher/main.c
  else
    clang -O2 -o "$BIN" backend/launcher/main.c
  fi
  echo "$ROOT" > "$APP/Contents/Resources/root"
  cat > "$APP/Contents/Info.plist" <<APPEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleIdentifier</key><string>$LABEL</string>
  <key>CFBundleName</key><string>JARVIS</string>
  <key>CFBundleDisplayName</key><string>JARVIS</string>
  <key>CFBundleExecutable</key><string>JARVIS</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>LSUIElement</key><true/>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>NSMicrophoneUsageDescription</key><string>"헤이 자비스"를 듣고 음성 명령을 받기 위해 마이크를 사용합니다.</string>
  <key>NSLocalNetworkUsageDescription</key><string>귀가 감지와 홈 네트워크 보안 감시를 위해 집 네트워크의 기기를 확인합니다.</string>
  <key>NSAppleEventsUsageDescription</key><string>음악 재생·앱 제어를 위해 다른 앱을 조작합니다.</string>
</dict>
</plist>
APPEOF
  codesign --force --sign - "$APP" >/dev/null
}

write_plist() {
  mkdir -p "$LOGDIR" "$(dirname "$PLIST")"
  cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>$BIN</string></array>
  <key>AssociatedBundleIdentifiers</key><string>$LABEL</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>15</integer>
  <key>ProcessType</key><string>Interactive</string>
  <key>LimitLoadToSessionType</key><string>Aqua</string>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
</dict>
</plist>
EOF
}

case "${1:-status}" in
  install)
    command -v uv >/dev/null || { echo "uv가 없어요. 먼저 ./run.sh 를 한 번 실행해 설치하세요."; exit 1; }
    command -v bun >/dev/null || { echo "bun이 없어요: brew install oven-sh/bun/bun"; exit 1; }
    command -v claude >/dev/null || { echo "claude가 없어요. 먼저 ./run.sh 를 한 번 실행해 설치·로그인하세요."; exit 1; }
    if ports_busy_by_others; then exit 1; fi
    echo "▶ 처음 설정 확인 (Google·Spotify 로그인 등)"
    (cd backend && uv run python -m jarvis.setup)
    echo "▶ 화면 빌드"
    (cd frontend && { [ -d node_modules ] || bun install; } && bun run build)
    build_app
    write_plist
    loaded && launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    launchctl bootstrap "$DOMAIN" "$PLIST"
    echo "  처음 켜질 때 'JARVIS'가 문서 폴더·마이크·로컬 네트워크 접근을 물으면 모두 [허용]을 눌러 주세요."
    echo "✓ 설치 완료: 지금 켜졌고, 앞으로 로그인할 때마다 자동으로 켜집니다."
    echo "  잠시 뒤 자비스 화면이 열립니다. 상태: ./jarvis.sh status / 기록: ./jarvis.sh logs"
    ;;
  uninstall)
    loaded && launchctl bootout "$DOMAIN/$LABEL" || true
    rm -f "$PLIST"; rm -rf "$APP"
    echo "✓ 자동 실행을 해제하고 껐어요."
    ;;
  start)
    [ -f "$PLIST" ] || { echo "먼저 ./jarvis.sh install"; exit 1; }
    loaded && { launchctl kickstart "$DOMAIN/$LABEL"; } || launchctl bootstrap "$DOMAIN" "$PLIST"
    echo "✓ 켰어요."
    ;;
  stop)
    loaded && launchctl bootout "$DOMAIN/$LABEL" || true
    echo "✓ 껐어요. (다음 로그인 때 다시 켜집니다. 아예 끄려면 ./jarvis.sh uninstall)"
    ;;
  deploy)
    [ -f "$PLIST" ] || { echo "먼저 ./jarvis.sh install"; exit 1; }
    if ports_busy_by_others; then exit 1; fi
    echo "▶ 1/4 백엔드 검사"
    (cd backend && uv sync -q && uv run python -c "import jarvis.server, jarvis.setup" ) \
      || { echo "✗ 백엔드 코드에 오류가 있어요. 운영 중인 자비스는 그대로 둡니다."; exit 1; }
    echo "▶ 2/4 화면 검사"
    (cd frontend && { [ node_modules -nt package.json ] || bun install; } && bunx tsc --noEmit -p .) \
      || { echo "✗ 화면 코드에 오류가 있어요. 운영 중인 자비스는 그대로 둡니다."; exit 1; }
    echo "▶ 3/4 화면 빌드 (운영 화면과 별도 폴더)"
    rm -rf frontend/.next-staging
    (cd frontend && NEXT_DIST_DIR=.next-staging bun run build) \
      || { rm -rf frontend/.next-staging; echo "✗ 빌드 실패. 운영 중인 자비스는 그대로 둡니다."; exit 1; }
    echo "▶ 4/4 교체하고 다시 켜기"
    loaded && launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    for i in $(seq 1 20); do lsof -nP -iTCP:8765 -iTCP:3000 -sTCP:LISTEN >/dev/null 2>&1 || break; sleep 1; done
    rm -rf frontend/.next-prev
    [ -d frontend/.next ] && mv frontend/.next frontend/.next-prev
    mv frontend/.next-staging frontend/.next
    build_app; write_plist
    [ -d frontend/.next-prev/dev ] && mv frontend/.next-prev/dev frontend/.next/dev   # 개발 서버 캐시는 유지
    launchctl bootstrap "$DOMAIN" "$PLIST"
    printf "  켜지는 중"
    for i in $(seq 1 90); do
      if curl -s -m 2 http://127.0.0.1:8765/health >/dev/null && curl -s -m 2 -o /dev/null http://127.0.0.1:3000; then
        echo; echo "✓ 배포 완료. 이전 화면 빌드는 frontend/.next-prev 에 남겨 뒀어요 (./jarvis.sh rollback)."; exit 0
      fi
      printf "."; sleep 2
    done
    echo; echo "✗ 3분이 지나도 응답이 없어요. 최근 기록:"; tail -n 30 "$LOG"; exit 1
    ;;
  rollback)
    [ -d frontend/.next-prev ] || { echo "되돌릴 이전 화면 빌드가 없어요."; exit 1; }
    loaded && launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    sleep 2
    rm -rf frontend/.next-bad; mv frontend/.next frontend/.next-bad; mv frontend/.next-prev frontend/.next
    [ -d frontend/.next-bad/dev ] && mv frontend/.next-bad/dev frontend/.next/dev
    rm -rf frontend/.next-bad
    touch frontend/.next/BUILD_ID   # 자동 재빌드가 되돌린 걸 덮어쓰지 않게
    launchctl bootstrap "$DOMAIN" "$PLIST"
    echo "✓ 화면을 이전 빌드로 되돌렸어요. (백엔드 코드는 되돌리지 않아요)"
    ;;
  restart)
    [ -f "$PLIST" ] || { echo "먼저 ./jarvis.sh install"; exit 1; }
    if loaded; then launchctl kickstart -k "$DOMAIN/$LABEL"; else launchctl bootstrap "$DOMAIN" "$PLIST"; fi
    echo "✓ 다시 켜는 중이에요. 화면 코드가 바뀌었으면 빌드 때문에 1~2분 걸립니다. (./jarvis.sh logs)"
    ;;
  status)
    if loaded; then
      pid=$(launchctl print "$DOMAIN/$LABEL" | awk '/pid =/{print $3; exit}')
      echo "● 서비스: 실행 중 (PID ${pid:-?})"
    else
      echo "○ 서비스: 꺼짐"
    fi
    if curl -s -m 2 http://127.0.0.1:8765/health >/dev/null; then echo "● 두뇌(8765): 응답함"; else echo "○ 두뇌(8765): 응답 없음"; fi
    if curl -s -m 2 -o /dev/null http://127.0.0.1:3000; then echo "● 화면(3000): 응답함"; else echo "○ 화면(3000): 응답 없음"; fi
    ;;
  logs)
    touch "$LOG"; tail -n 50 -f "$LOG"
    ;;
  open)
    if [ -d "/Applications/Google Chrome.app" ]; then
      mkdir -p "$HOME/.jarvis/hud-chrome"
      open -na "/Applications/Google Chrome.app" --args --user-data-dir="$HOME/.jarvis/hud-chrome" \
        --app=http://localhost:3000 --start-fullscreen --no-first-run --no-default-browser-check \
        --disable-session-crashed-bubble --autoplay-policy=no-user-gesture-required
    else
      open http://localhost:3000
    fi
    ;;
  *)
    sed -n '2,9p' "$0"; exit 1
    ;;
esac
