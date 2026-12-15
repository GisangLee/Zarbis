"""관리자 권한 감시 모드 (macOS): tcpdump로 이 컴퓨터에 들어오는 패킷을 실시간 관찰해 공격 패턴을 찾는다.

- 시작할 때 한 번 macOS 암호 창이 뜬다 (사용자 확인 후). 이후 재부팅이나 "감시 모드 꺼줘"까지 계속.
- tcpdump는 캡처 장치만 관리자 권한으로 열고 곧바로 사용자 권한으로 내려간다(-Z). 결과 파일도 사용자 소유.
- 관리자 권한으로 실행하는 명령은 사용자 폴더의 파일을 실행하지 않고 명령 문자열을 직접 넘긴다
  (사용자 권한 악성코드가 스크립트를 바꿔치기해 관리자 권한을 얻는 것을 막기 위해).
- 끄기는 정지 파일만 만들면 되므로 암호가 필요 없다.

감지 (60초마다 분석)
  포트 스캔 · SYN 플러드 · 로그인 포트 반복 접속(무차별 대입) · ARP 스푸핑(공유기 사칭) · 네트워크 스캔 · 핑 스윕
본문(내용)은 보지 않는다: 연결 시도(SYN), ARP, 핑 헤더만 본다.
"""

import base64
import getpass
import os
import platform
import re
import subprocess
import time
from collections import defaultdict
from pathlib import Path

from .. import guard
from . import confirm, mcp

SYSTEM = platform.system()
# ~/Documents는 macOS 개인정보 보호 폴더라 관리자 셸이 못 쓸 수 있어서 홈의 숨김 폴더를 쓴다
DIR = Path.home() / ".jarvis" / "deep"
DIR.mkdir(parents=True, exist_ok=True)
os.chmod(DIR.parent, 0o700)
LOG = DIR / "packets.log"
STOP = DIR / "stop"
ERR = DIR / "tcpdump.err"
STATE = {"offset": 0, "started": 0.0, "analyzed": 0, "detections": 0}
LOGIN_PORTS = {21: "FTP", 22: "SSH", 23: "Telnet", 445: "파일 공유(SMB)", 548: "AFP", 3389: "원격 데스크톱", 5900: "화면 공유"}
MAX_LOG = 50 * 1024**2

_LINE = re.compile(r"^(\d+\.\d+) (IP6?|ARP),? (.*)$")
_SYN = re.compile(r"(\S+)\.(\d+) > (\S+)\.(\d+): Flags \[S\]")
_ICMP = re.compile(r"(\S+) > (\S+): ICMP6? echo request")
_ARP_REPLY = re.compile(r"Reply (\d+\.\d+\.\d+\.\d+) is-at ([0-9a-f:]+)")
_ARP_REQ = re.compile(r"Request who-has (\d+\.\d+\.\d+\.\d+) tell (\d+\.\d+\.\d+\.\d+)")


LABEL = "com.jarvis.deepwatch"
_MARK = "-n -l -tt -i"  # 자비스가 띄운 tcpdump를 알아보는 표시


def active() -> bool:
    if SYSTEM != "Darwin":
        return False
    r = subprocess.run(["/usr/bin/pgrep", "-f", f"tcpdump .*{_MARK}"], capture_output=True)
    return r.returncode == 0


def _bpf_ok() -> bool:
    """관리자 암호 없이 패킷을 볼 수 있나 (Wireshark의 ChmodBPF 등으로 access_bpf 그룹이면 가능)."""
    return os.access("/dev/bpf0", os.R_OK | os.W_OK)


def _job(iface: str, me: str, as_root: bool) -> str:
    """launchd가 실행할 감시 작업. 자비스(파이썬)나 IDE 아래에서 tcpdump를 돌리면, 그 앱에 macOS
    '로컬 네트워크' 권한이 없을 때 캡처가 막힌다 → launchd가 직접 실행하게 맡긴다.
    submit 작업은 끝나면 launchd가 다시 띄우므로, 멈춤 파일이 있거나 기한(7일)이 지나면 등록을 지운다."""
    user = getpass.getuser()
    flt = (f"(tcp[tcpflags] & (tcp-syn|tcp-ack) == tcp-syn and dst host {me}) or arp or "
           f"(icmp[icmptype] == icmp-echo and dst host {me})")
    if as_root:  # 장치를 연 뒤 바로 일반 사용자 권한으로 내려가고, 기록도 사용자 권한으로 쓴다
        cap = (f"/usr/sbin/tcpdump -Z {user} {_MARK} {iface} '{flt}' 2>\"$ERR\" | "
               f"/usr/bin/su {user} -c \"exec /bin/cat >> '$OUT'\" &")
    else:
        cap = f"/usr/sbin/tcpdump {_MARK} {iface} '{flt}' 2>\"$ERR\" >> \"$OUT\" &"
    return f"""
STOP='{STOP}'; OUT='{LOG}'; ERR='{ERR}'
[ -e "$STOP" ] && {{ /bin/launchctl remove {LABEL}; exit 0; }}
{cap}
n=0
while [ ! -e "$STOP" ] && [ $n -lt 201600 ]; do sleep 3; n=$((n+1)); done
/usr/bin/pkill -f "tcpdump .*{_MARK}"
/bin/launchctl remove {LABEL}
"""


def _submit_cmd(job: str) -> str:
    jb = base64.b64encode(job.encode()).decode()
    return (f"/bin/launchctl remove {LABEL} 2>/dev/null; "
            f"/bin/launchctl submit -l {LABEL} -- /bin/sh -c \"echo {jb} | /usr/bin/base64 -D | /bin/sh\"")


def _start_cmd(iface: str, me: str) -> str:
    """관리자 셸용: 사용자 파일을 실행하지 않고 base64로 받은 명령을 바로 실행."""
    b64 = base64.b64encode(_submit_cmd(_job(iface, me, True)).encode()).decode()
    return f"echo {b64} | /usr/bin/base64 -D | /bin/sh"


def _runner(iface: str, me: str, no_password: bool):
    def run() -> str:
        STOP.unlink(missing_ok=True)
        LOG.touch()
        STATE.update(offset=LOG.stat().st_size, started=time.time())
        ERR.unlink(missing_ok=True)
        if no_password:
            r = subprocess.run(["/bin/sh", "-c", _submit_cmd(_job(iface, me, False))],
                               capture_output=True, text=True, timeout=30)
        else:
            cmd = _start_cmd(iface, me).replace("\\", "\\\\").replace('"', '\\"')
            r = subprocess.run(["osascript", "-e", f'do shell script "{cmd}" with administrator privileges'],
                               capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            return f"Not started: {r.stderr.strip()[:200] or 'cancelled'}."
        ok = False
        for _ in range(16):  # launchd가 작업을 띄우기까지 잠깐 걸린다
            time.sleep(0.5)
            if active():
                ok = True
                break
        if ok:
            guard.record("deep_monitor", "info", "관리자 감시 모드 시작", {"interface": iface, "ip": me}, dedupe_s=1)
        if ok:
            return "Admin monitoring mode is on (until stopped or reboot)."
        why = ERR.read_text(errors="replace").strip()[-300:] if ERR.exists() else ""
        guard.record("deep_monitor", "warn", "관리자 감시 모드 시작 실패", {"reason": why or "unknown"}, dedupe_s=1)
        return f"The packet capture (tcpdump) exited right away. tcpdump said: {why or '(nothing)'}"

    return run


def start_now() -> str:
    """외출 모드 등에서 확인 없이 켜기: 암호가 필요 없는 Mac에서만."""
    if active():
        return "already on"
    if not _bpf_ok():
        return "needs password"
    from .netguard import _gateway, _my_net
    _, iface = _gateway()
    me, _ = _my_net(iface)
    if not iface or not me:
        return "no network"
    return _runner(iface, me, True)()


@mcp.tool()
def security_deep_monitor(action: str = "status") -> dict | str:
    """Admin-level real-time attack detection on this Mac (packet headers only, never contents).
    action: 'start' (asks the user to confirm; macOS asks for the password once unless this Mac already has packet
    capture permission), 'stop' (no password),
    'status'. Detects port scans, SYN floods, repeated login attempts, ARP spoofing, network scans, ping sweeps."""
    if SYSTEM != "Darwin":
        return "Admin monitoring mode is macOS-only for now."
    if action == "stop":
        if not active():
            return "Admin monitoring mode is not running."
        STOP.touch()
        guard.record("deep_monitor", "info", "관리자 감시 모드 종료", dedupe_s=1)
        return "Stopping admin monitoring mode (within a few seconds)."
    if action == "start":
        if active():
            return "Admin monitoring mode is already running."
        from .netguard import _gateway, _my_net
        _, iface = _gateway()
        me, _ = _my_net(iface)
        if not iface or not me:
            return "No active network interface."

        run = _runner(iface, me, no_password := _bpf_ok())
        return confirm.propose("관리자 감시 모드 시작: 이 컴퓨터로 들어오는 연결 시도·ARP·핑을 실시간 감시 "
                               + ("(이 Mac은 패킷 권한이 있어 암호 없이 시작)" if no_password
                                  else "(확인 후 macOS가 암호를 한 번 묻습니다)"), run)
    on = active()
    return {"active": on, "since": time.strftime("%Y-%m-%d %H:%M", time.localtime(STATE["started"])) if on and STATE["started"] else None,
            "packets_analyzed": STATE["analyzed"], "detections": STATE["detections"]}


def analyze() -> list[dict]:
    """새로 쌓인 패킷 기록을 분석해 공격 패턴을 보안 이벤트로 남긴다 (서버가 60초마다 호출)."""
    if not LOG.exists():
        return []
    size = LOG.stat().st_size
    if size < STATE["offset"]:
        STATE["offset"] = 0
    if size == STATE["offset"]:
        return []
    with LOG.open(errors="replace") as f:
        f.seek(STATE["offset"])
        lines = f.readlines()
        STATE["offset"] = f.tell()
    from .netguard import _gateway, _load, _my_net

    gw, iface = _gateway()
    me, _ = _my_net(iface)
    base_gw_mac = _load().get("gateway", {}).get(gw)

    syn_ports: dict[str, set] = defaultdict(set)
    syn_count: dict[str, int] = defaultdict(int)
    login: dict[tuple, int] = defaultdict(int)
    icmp: dict[str, int] = defaultdict(int)
    arp_macs: dict[str, set] = defaultdict(set)
    arp_scan: dict[str, set] = defaultdict(set)
    t_first = t_last = 0.0
    for line in lines:
        m = _LINE.match(line.strip())
        if not m:
            continue
        ts = float(m.group(1))
        t_first = t_first or ts
        t_last = ts
        body = m.group(3)
        if (s := _SYN.search(body)):
            src, dport = s.group(1), int(s.group(4))
            syn_ports[src].add(dport)
            syn_count[src] += 1
            if dport in LOGIN_PORTS:
                login[(src, dport)] += 1
        elif (i := _ICMP.search(body)):
            icmp[i.group(1)] += 1
        elif (a := _ARP_REPLY.search(body)):
            arp_macs[a.group(1)].add(a.group(2).lower())
        elif (q := _ARP_REQ.search(body)):
            if q.group(2) != me:
                arp_scan[q.group(2)].add(q.group(1))
    STATE["analyzed"] += len(lines)
    span = max(60.0, t_last - t_first)
    per_min = 60.0 / span
    found = []

    def hit(kind, sev, title, **detail):
        ev = guard.record(kind, sev, title, {"source": "관리자 감시 모드", **detail}, dedupe_s=900)
        if ev:
            found.append(ev)

    for src, ports in syn_ports.items():
        if len(ports) >= 12:
            sample = sorted(ports)[:12]
            hit("port_scan", "high", "포트 스캔 감지", key=src, attacker=src, ports=len(ports), sample=sample,
                reason=f"{src}가 이 컴퓨터의 포트 {len(ports)}개를 연달아 두드렸습니다 (열린 문 찾기).")
        if syn_count[src] * per_min >= 300:
            hit("syn_flood", "high", "SYN 플러드 공격 의심", key=src, attacker=src, per_minute=round(syn_count[src] * per_min),
                reason=f"{src}에서 분당 약 {round(syn_count[src] * per_min)}번 연결 시도 (서비스 마비 공격 패턴).")
    for (src, port), n in login.items():
        if n >= 15:
            hit("brute_force", "medium", f"{LOGIN_PORTS[port]} 반복 접속 시도", key=f"{src}:{port}", attacker=src, port=port,
                attempts=n, reason=f"{src}가 {LOGIN_PORTS[port]}({port}번)에 {n}번 접속을 시도했습니다 (비밀번호 대입 의심).")
    for ip, macs in arp_macs.items():
        if ip == gw and base_gw_mac and any(m != base_gw_mac for m in macs):
            hit("arp_spoof", "high", "공유기 사칭(ARP 스푸핑) 감지", key=ip, claimed=sorted(macs), expected=base_gw_mac,
                reason=f"다른 기기가 공유기({gw})인 척 응답했습니다. 중간에서 통신을 엿보려는 공격 패턴입니다.")
        elif len(macs) > 1:
            hit("arp_conflict", "high", "주소 충돌(ARP 스푸핑 의심)", key=ip, ip=ip, macs=sorted(macs),
                reason=f"{ip} 주소를 서로 다른 기기 {len(macs)}대가 동시에 자기 것이라고 주장합니다.")
    for src, targets in arp_scan.items():
        if len(targets) >= 40:
            hit("network_scan", "medium", "네트워크 스캔 감지", key=src, scanner=src, targets=len(targets),
                reason=f"{src}가 네트워크의 주소 {len(targets)}개를 차례로 찾고 있습니다 (기기 탐색 활동).")
    for src, n in icmp.items():
        if n * per_min >= 30:
            hit("ping_sweep", "low", "반복 핑", key=src, source=src, per_minute=round(n * per_min),
                reason=f"{src}에서 분당 약 {round(n * per_min)}번 핑을 보냈습니다.")
    STATE["detections"] += len(found)
    if size > MAX_LOG:  # 기록 파일이 커지면 비운다 (분석은 끝났으므로)
        with LOG.open("w"):
            pass
        STATE["offset"] = 0
    return found
