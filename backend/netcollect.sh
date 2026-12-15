#!/usr/bin/env bash
# macOS 네트워크 정보 수집기 (읽기 전용).
# Homebrew 파이썬이 실행한 netstat/arp는 macOS가 연결·기기 정보를 가린 빈 결과를 준다.
# 그래서 run.sh/service.sh가 이 스크립트를 ~/.jarvis 로 복사해 별도 launchd 작업으로 띄우고, 자비스는 스냅샷 파일을 읽는다.
# (JARVIS.app 아래에서 돌리면 로컬 네트워크 권한을 켜도 arp/netstat이 빈 결과를 준다)
# 인자: 감시할 run.sh의 PID (끝나면 같이 종료).
# 요청 파일(req)이 생기면 즉시, 아니면 60초마다 갱신한다.
# 문서 폴더 밖(~/.jarvis/snap)에 쓴다: 문서 폴더는 macOS가 보호해서 launchd 작업이 못 쓴다
DIR="${JARVIS_SNAP_DIR:-$HOME/.jarvis/snap}"
OWNER="${1:-$PPID}"
mkdir -p "$DIR" && chmod 700 "$DIR"
echo $$ > "$DIR/collector.pid"
PATH=/usr/bin:/bin:/usr/sbin:/sbin
last=0
lastsweep=0
while true; do
  now=$(date +%s)
  if [ -e "$DIR/req" ] || [ $((now - last)) -ge 60 ]; then
    rm -f "$DIR/req"
    # 귀가 감지: 휴대폰 주소에 핑을 보내 ARP 항목을 새로 고친다 (probe 파일의 IP만, 형식 검사)
    if [ -f "$DIR/probe" ]; then
      while read -r ip; do
        [[ "$ip" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] && ping -c1 -t1 "$ip" >/dev/null 2>&1 &
      done < "$DIR/probe"
      wait
    fi
    # 주소가 바뀐 휴대폰을 찾기 위해 2분마다 같은 네트워크 전체에 UDP 한 번씩 (ARP 표 채우기)
    if [ -f "$DIR/sweep" ] && [ $((now - lastsweep)) -ge 120 ]; then
      pre=$(head -1 "$DIR/sweep")
      if [[ "$pre" =~ ^[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}$ ]]; then
        for i in $(seq 1 254); do (echo -n > "/dev/udp/$pre.$i/9") 2>/dev/null & done
        wait; sleep 1
      fi
      lastsweep=$now
    fi
    netstat -anv -p tcp > "$DIR/.netstat" 2>/dev/null && mv "$DIR/.netstat" "$DIR/netstat.txt"
    arp -an > "$DIR/.arp" 2>/dev/null && mv "$DIR/.arp" "$DIR/arp.txt"
    arp -anx > "$DIR/.arpx" 2>/dev/null && mv "$DIR/.arpx" "$DIR/arpx.txt"
    date +%s > "$DIR/stamp"
    last=$now
  fi
  # run.sh가 끝나면 같이 종료 (launchd가 다시 띄우지 않도록 작업 등록도 지운다)
  if ! kill -0 "$OWNER" 2>/dev/null; then
    launchctl remove com.jarvis.netcollect 2>/dev/null
    exit 0
  fi
  sleep 0.5
done
