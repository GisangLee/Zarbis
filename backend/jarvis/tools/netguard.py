"""네트워크 보안 감시 (방어 전용, 관리자 권한 없이 동작).

볼 수 있는 것
  - 같은 네트워크의 기기 목록: 새 기기·처음 보는 기기 (UDP로 한 번씩 두드려 ARP 표를 채운다)
  - 중간자 공격(ARP 스푸핑): 공유기 MAC이 바뀌었거나 다른 기기와 같은 MAC을 쓰는지
  - 이 Mac에서 네트워크에 열려 있는 포트와 그 프로그램, 밖에서 들어와 있는 연결
  - 방화벽·스텔스 모드, DNS 변조, Wi-Fi 암호화, 원격 로그인(SSH) 실패 기록, 시스템 보호 기능
  - 자비스 자체에 대한 무단 접근 시도 (guard.py가 기록)
볼 수 없는 것 (솔직하게 알려 준다)
  - 다른 기기 사이의 통신, 패킷 내용 (공유기나 별도 장비가 필요)
  - 관리자 권한이 필요한 시스템 프로세스의 일부 연결

monitor_tick()을 서버가 3분마다 불러 기준선과 비교하고, 달라진 점을 보안 이벤트로 남긴다.
"""

import ipaddress
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psutil

from .. import events, guard
from . import confirm, mcp

SYSTEM = platform.system()
BASELINE = guard.SEC_DIR / "baseline.json"
_lock = threading.Lock()

# 잘 알려진 위험 포트 (네트워크에 열려 있으면 침입 경로가 될 수 있음)
RISKY_PORTS = {
    22: ("SSH 원격 로그인", "high"), 23: ("Telnet", "high"), 3389: ("원격 데스크톱", "high"),
    5900: ("화면 공유(VNC)", "high"), 445: ("파일 공유(SMB)", "medium"), 548: ("파일 공유(AFP)", "medium"),
    3306: ("MySQL DB", "medium"), 5432: ("PostgreSQL DB", "medium"), 6379: ("Redis DB", "high"),
    27017: ("MongoDB", "high"), 9200: ("Elasticsearch", "high"), 2375: ("Docker API", "high"),
    11434: ("Ollama AI 서버", "medium"), 8888: ("Jupyter", "high"),
}
# 흔한 앱이 여는 포트 (대개 정상)
KNOWN_APPS = {
    "Spotify": "같은 와이파이의 Spotify 기기 찾기", "steam_osx": "Steam 게임 스트리밍·다운로드",
    "rapportd": "애플 기기 연동(Handoff·AirDrop)", "ControlCenter": "AirPlay 수신", "sharingd": "AirDrop",
    "CrossEXService": "CrossEX 보안 프로그램(은행·관공서 사이트용)", "launchd": "macOS 시스템 서비스",
    "innorixet": "이노릭스 파일전송(관공서·은행 사이트용)", "innorixes": "이노릭스 파일전송(관공서·은행 사이트용)",
}
KNOWN_DNS = {
    "168.126.63.1": "KT", "168.126.63.2": "KT", "210.220.163.82": "SK브로드밴드", "219.250.36.130": "SK브로드밴드",
    "164.124.101.2": "LG U+", "203.248.252.2": "LG U+", "1.1.1.1": "Cloudflare", "1.0.0.1": "Cloudflare",
    "8.8.8.8": "Google", "8.8.4.4": "Google", "9.9.9.9": "Quad9", "208.67.222.222": "OpenDNS",
}


def _run(cmd: list[str], timeout: float = 15) -> str:
    # 실행 환경에 따라 PATH에 /usr/sbin(netstat, arp 등)이 없을 수 있다
    if SYSTEM != "Windows" and not shutil.which(cmd[0]):
        for d in ("/usr/sbin", "/sbin", "/usr/bin", "/bin"):
            if os.path.exists(f"{d}/{cmd[0]}"):
                cmd = [f"{d}/{cmd[0]}", *cmd[1:]]
                break
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, errors="replace").stdout
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return ""


def _norm_mac(m: str) -> str:
    parts = re.split(r"[:-]", m.lower())
    return ":".join(p.zfill(2) for p in parts) if len(parts) == 6 else m.lower()


def _random_mac(mac: str) -> bool:
    """휴대폰 등이 개인정보 보호용으로 쓰는 임의 MAC (두 번째 비트가 1)."""
    try:
        return bool(int(mac.split(":")[0], 16) & 0b10)
    except ValueError:
        return False


# ── 네트워크 정보 ───────────────────────────────────────────────
def _gateway() -> tuple[str, str]:
    if SYSTEM == "Darwin":
        out = _run(["route", "-n", "get", "default"])
        gw = re.search(r"gateway:\s*(\S+)", out)
        itf = re.search(r"interface:\s*(\S+)", out)
        return (gw.group(1) if gw else ""), (itf.group(1) if itf else "")
    if SYSTEM == "Windows":
        out = _run(["route", "print", "0.0.0.0"])
        m = re.search(r"0\.0\.0\.0\s+0\.0\.0\.0\s+(\d+\.\d+\.\d+\.\d+)\s+(\d+\.\d+\.\d+\.\d+)", out)
        return (m.group(1), m.group(2)) if m else ("", "")
    out = _run(["ip", "route", "show", "default"])
    m = re.search(r"via (\S+) dev (\S+)", out)
    return (m.group(1), m.group(2)) if m else ("", "")


def _my_net(itf: str) -> tuple[str, ipaddress.IPv4Network | None]:
    for name, addrs in psutil.net_if_addrs().items():
        if itf and name != itf and SYSTEM != "Windows":
            continue
        for a in addrs:
            if a.family == socket.AF_INET and not a.address.startswith("127.") and a.netmask:
                if SYSTEM == "Windows" and itf and a.address != itf:
                    continue
                return a.address, ipaddress.ip_network(f"{a.address}/{a.netmask}", strict=False)
    return "", None


# 수집기(netcollect.sh)가 쓰는 곳. 문서 폴더 밖이어야 launchd 작업이 쓸 수 있다.
SNAP = Path(os.environ.get("JARVIS_SNAP_DIR") or Path.home() / ".jarvis" / "snap")


def _snapshot(name: str) -> str | None:
    """run.sh가 띄운 수집기(netcollect.sh)의 최신 스냅샷. 수집기가 없으면 None."""
    pidf = SNAP / "collector.pid"
    try:
        os.kill(int(pidf.read_text().strip()), 0)
    except (OSError, ValueError):
        return None
    stamp = SNAP / "stamp"
    before = stamp.stat().st_mtime if stamp.exists() else 0
    if time.time() - before > 5:  # 5초보다 오래됐으면 새로 받아 온다
        (SNAP / "req").touch()
        for _ in range(40):
            time.sleep(0.1)
            if stamp.exists() and stamp.stat().st_mtime > before:
                break
    try:
        return (SNAP / name).read_text(errors="replace")
    except OSError:
        return None


def _netstat_tcp() -> str:
    # Homebrew 파이썬이 실행한 netstat은 macOS가 인터넷 연결 목록을 가려서, 수집기 스냅샷을 먼저 쓴다
    out = (_snapshot("netstat.txt") if SYSTEM == "Darwin" else None) or _run(["netstat", "-anv", "-p", "tcp"])
    return "\n".join(l for l in out.splitlines() if l.startswith(("tcp4", "tcp6", "tcp46")))


def _arp() -> dict[str, str]:
    """IP → MAC (멀티캐스트·브로드캐스트·불완전 항목 제외)."""
    out = (_snapshot("arp.txt") if SYSTEM == "Darwin" else None) or \
        _run(["arp", "-an"] if SYSTEM != "Windows" else ["arp", "-a"])
    if SYSTEM == "Darwin" and not out.strip():
        # arp가 빈 결과를 주는 환경: 라우팅 표의 링크 계층 항목(IP → MAC)으로 대신
        out = "\n".join(f"({c[0]}) at {c[1]}" for c in (l.split() for l in _run(["netstat", "-rn", "-f", "inet"]).splitlines())
                        if len(c) >= 2 and re.fullmatch(r"\d+\.\d+\.\d+\.\d+", c[0]) and ":" in c[1])
    table = {}
    for line in out.splitlines():
        m = re.search(r"\(?(\d+\.\d+\.\d+\.\d+)\)?\s+(?:at\s+)?([0-9a-fA-F]{1,2}(?:[:-][0-9a-fA-F]{1,2}){5})", line)
        if not m:
            continue
        ip, mac = m.group(1), _norm_mac(m.group(2))
        if mac in ("ff:ff:ff:ff:ff:ff",) or mac.startswith("01:00:5e") or mac.startswith("33:33"):
            continue
        if ip.startswith(("224.", "239.", "255.")) or ip.endswith(".255"):
            continue
        table[ip] = mac
    return table


def _knock(net: ipaddress.IPv4Network, me: str) -> None:
    """같은 네트워크의 모든 주소에 UDP 한 번씩 보내 ARP 표를 채운다 (가벼움, /24까지만)."""
    if net.num_addresses > 256:
        net = ipaddress.ip_network(f"{me}/24", strict=False)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setblocking(False)
    for host in net.hosts():
        try:
            s.sendto(b"", (str(host), 9))
        except OSError:
            pass
    s.close()
    time.sleep(2.0)


def _hostname(ip: str) -> str:
    try:
        return socket.gethostbyaddr(ip)[0].removesuffix(".local").removesuffix(".")
    except (OSError, UnicodeError):
        return ""


def _listeners() -> list[dict]:
    """이 컴퓨터에서 연결을 기다리는 TCP 포트와 프로그램."""
    out: list[dict] = []
    if SYSTEM == "Darwin":
        for line in _netstat_tcp().splitlines():
            if "LISTEN" not in line:
                continue
            cols = line.split()
            local = cols[3]
            m = re.search(r"(?:LISTEN|ESTABLISHED)\s+\d+\s+\d+\s+\d+\s+\d+\s+(.+?):(\d+)\s", line)
            proc = m.group(1).strip() if m else "?"
            pid = int(m.group(2)) if m else 0
            host, _, port = local.rpartition(".")
            out.append({"host": host, "port": int(port) if port.isdigit() else 0, "process": proc, "pid": pid})
    else:
        try:
            for c in psutil.net_connections("tcp"):
                if c.status == psutil.CONN_LISTEN and c.laddr:
                    try:
                        proc = psutil.Process(c.pid).name() if c.pid else "?"
                    except psutil.Error:
                        proc = "?"
                    out.append({"host": c.laddr.ip, "port": c.laddr.port, "process": proc, "pid": c.pid or 0})
        except psutil.AccessDenied:
            pass
    seen, uniq = set(), []
    for l in out:
        k = (l["host"], l["port"], l["process"])
        if k not in seen:
            seen.add(k)
            uniq.append(l)
    return uniq


def _exposed(listeners: list[dict]) -> list[dict]:
    """네트워크(다른 기기)에서 접근 가능한 포트만."""
    res = []
    for l in listeners:
        h = l["host"]
        if h.startswith("127.") or h in ("::1", "localhost") or h.startswith("fe80"):
            continue
        port = l["port"]
        risky = RISKY_PORTS.get(port)
        proc = l["process"].split()[0] if l["process"] else "?"
        known = next((v for k, v in KNOWN_APPS.items() if l["process"].startswith(k)), None)
        level = risky[1] if risky else ("info" if known else "low")
        res.append({"port": port, "process": l["process"], "pid": l["pid"], "level": level,
                    "what": risky[0] if risky else (known or "알 수 없는 서비스")})
    order = {"high": 0, "medium": 1, "low": 2, "info": 3}
    res.sort(key=lambda x: (order[x["level"]], x["port"]))
    return res


def _inbound(listeners: list[dict]) -> list[dict]:
    """밖에서 이 컴퓨터의 열린 포트로 들어와 있는 연결."""
    ports = {l["port"] for l in listeners if not l["host"].startswith("127.")}
    res = []
    if SYSTEM == "Darwin":
        for line in _netstat_tcp().splitlines():
            if "ESTABLISHED" not in line:
                continue
            cols = line.split()
            lhost, _, lport = cols[3].rpartition(".")
            rhost, _, rport = cols[4].rpartition(".")
            if lport.isdigit() and int(lport) in ports and not rhost.startswith("127."):
                m = re.search(r"(?:LISTEN|ESTABLISHED)\s+\d+\s+\d+\s+\d+\s+\d+\s+(.+?):(\d+)\s", line)
                res.append({"local_port": int(lport), "remote": rhost, "process": m.group(1).strip() if m else "?"})
    else:
        try:
            for c in psutil.net_connections("tcp"):
                if c.status == psutil.CONN_ESTABLISHED and c.laddr and c.raddr and c.laddr.port in ports \
                        and not c.raddr.ip.startswith("127."):
                    res.append({"local_port": c.laddr.port, "remote": c.raddr.ip, "process": str(c.pid)})
        except psutil.AccessDenied:
            pass
    out = []
    for r in res:
        try:
            ip = ipaddress.ip_address(r["remote"].split("%")[0])
        except ValueError:
            continue
        if ip.is_loopback or (ip.version == 6 and ip.ipv4_mapped and ip.ipv4_mapped.is_loopback):
            continue  # 이 컴퓨터 자신
        r["from"] = "같은 네트워크" if ip.is_private or ip.is_link_local else "인터넷"
        out.append(r)
    return out


def _firewall() -> dict:
    if SYSTEM == "Darwin":
        fw = "/usr/libexec/ApplicationFirewall/socketfilterfw"
        g = _run([fw, "--getglobalstate"])
        st = _run([fw, "--getstealthmode"])
        return {"enabled": "enabled" in g.lower() and "disabled" not in g.lower(),
                "stealth": "off" not in st.lower() and ("on" in st.lower() or "enabled" in st.lower())}
    if SYSTEM == "Windows":
        out = _run(["netsh", "advfirewall", "show", "allprofiles", "state"])
        states = re.findall(r"State\s+(ON|OFF)", out, re.I)
        return {"enabled": bool(states) and all(s.upper() == "ON" for s in states), "stealth": None}
    return {"enabled": None, "stealth": None}


def _dns() -> list[dict]:
    servers: list[str] = []
    if SYSTEM == "Darwin":
        servers = re.findall(r"nameserver\[\d+\]\s*:\s*(\S+)", _run(["scutil", "--dns"]))
    elif SYSTEM == "Windows":
        out = _run(["powershell", "-NoProfile", "-Command",
                    "(Get-DnsClientServerAddress -AddressFamily IPv4).ServerAddresses"])
        servers = [l.strip() for l in out.splitlines() if l.strip()]
    else:
        try:
            servers = re.findall(r"^nameserver\s+(\S+)", Path("/etc/resolv.conf").read_text(), re.M)
        except OSError:
            pass
    out = []
    for s in dict.fromkeys(servers):
        try:
            private = ipaddress.ip_address(s).is_private
        except ValueError:
            continue
        who = KNOWN_DNS.get(s) or ("공유기·내부" if private else None)
        out.append({"server": s, "provider": who or "알 수 없음", "trusted": who is not None})
    return out


def _wifi() -> dict:
    if SYSTEM != "Darwin":
        return {}
    try:
        d = json.loads(_run(["system_profiler", "SPAirPortDataType", "-json"], timeout=20) or "{}")
        for itf in d.get("SPAirPortDataType", [{}])[0].get("spairport_airport_interfaces", []):
            cur = itf.get("spairport_current_network_information")
            if cur:
                mode = cur.get("spairport_security_mode", "").replace("spairport_security_mode_", "")
                return {"security": mode, "weak": mode in ("none", "wep", "") or mode.startswith("wpa_")}
    except (json.JSONDecodeError, IndexError):
        pass
    return {}


def _system_protection() -> dict:
    if SYSTEM != "Darwin":
        return {}
    return {
        "gatekeeper": "enabled" in _run(["spctl", "--status"]),
        "sip": "enabled" in _run(["csrutil", "status"]),
        "filevault": "On" in _run(["fdesetup", "status"]),
    }


def _ssh_failures(listeners: list[dict]) -> dict | None:
    if not any(l["port"] == 22 and not l["host"].startswith("127.") for l in listeners):
        return None
    if SYSTEM != "Darwin":
        return {"enabled": True}
    out = _run(["log", "show", "--last", "24h", "--style", "compact", "--predicate",
                'process == "sshd" AND (eventMessage CONTAINS "Failed" OR eventMessage CONTAINS "Invalid user")'],
               timeout=60)
    lines = [l for l in out.splitlines() if "Failed" in l or "Invalid user" in l]
    ips: dict[str, int] = {}
    for l in lines:
        m = re.search(r"from (\d+\.\d+\.\d+\.\d+)", l)
        if m:
            ips[m.group(1)] = ips.get(m.group(1), 0) + 1
    return {"enabled": True, "failures_24h": len(lines), "top_sources": sorted(ips.items(), key=lambda x: -x[1])[:5]}


# ── 기준선 ──────────────────────────────────────────────────────
def _load() -> dict:
    if BASELINE.exists():
        try:
            return json.loads(BASELINE.read_text())
        except json.JSONDecodeError:
            pass
    return {"devices": {}, "gateway": {}, "exposed": []}


def _save(b: dict) -> None:
    BASELINE.write_text(json.dumps(b, ensure_ascii=False, indent=1))
    os.chmod(BASELINE, 0o600)


def _devices(knock: bool = True) -> tuple[list[dict], dict]:
    gw, itf = _gateway()
    me, net = _my_net(itf)
    if knock and net:
        _knock(net, me)
    table = _arp()
    if net:
        table = {ip: mac for ip, mac in table.items() if ipaddress.ip_address(ip) in net}
    with ThreadPoolExecutor(max_workers=16) as ex:
        names = dict(zip(table, ex.map(_hostname, table)))
    base = _load()
    devs = []
    for ip, mac in sorted(table.items(), key=lambda kv: tuple(int(x) for x in kv[0].split("."))):
        known = base["devices"].get(mac, {})
        devs.append({
            "ip": ip, "mac": mac, "name": known.get("name") or names.get(ip) or "",
            "role": "공유기" if ip == gw else ("이 컴퓨터" if ip == me else ""),
            "trusted": bool(known.get("trusted")) or ip in (gw, me),
            "new": not known, "random_mac": _random_mac(mac),
            "first_seen": known.get("first_seen", time.strftime("%Y-%m-%d %H:%M")),
        })
    return devs, {"gateway": gw, "gateway_mac": table.get(gw, ""), "me": me, "network": str(net or "")}


def _spoof_check(devs: list[dict], net: dict, base: dict) -> list[str]:
    """중간자 공격 징후."""
    warns = []
    gw_mac = net.get("gateway_mac")
    if gw_mac:
        same = [d["ip"] for d in devs if d["mac"] == gw_mac and d["ip"] != net["gateway"]
                and not d["ip"].startswith("169.254.")]
        if same:
            warns.append(f"공유기와 같은 MAC을 쓰는 기기가 있습니다({', '.join(same)}). ARP 스푸핑(중간자 공격) 의심.")
        old = base.get("gateway", {}).get(net["gateway"])
        if old and old != gw_mac:
            warns.append(f"공유기 MAC 주소가 바뀌었습니다({old} → {gw_mac}). 공유기를 바꾼 게 아니라면 중간자 공격 의심.")
    return warns


# ── 도구 ────────────────────────────────────────────────────────
@mcp.tool()
def security_scan() -> dict:
    """Full security check of this computer and the current network, done by JARVIS itself (~15 s; say
    "잠시만요" first). Finds devices on the network (new/unknown ones), signs of man-in-the-middle (ARP spoofing),
    ports this computer exposes to the network and the programs behind them, inbound connections, firewall,
    DNS tampering, Wi-Fi encryption, SSH login failures, OS protections, and recent blocked attacks on JARVIS
    itself. Shows it on the JARVIS screen. Answer: overall verdict first (any sign of intrusion or attack?),
    then the most important risks and what to do. Be honest about what cannot be seen."""
    with _lock:
        events.emit("security", kind="start")
        step = lambda label: events.emit("security", kind="step", label=label)  # noqa: E731
        step("네트워크 기기 탐색")
        devs, net = _devices()
        base = _load()
        step(f"기기 {len(devs)}대 식별 · 중간자 공격 검사")
        spoof = _spoof_check(devs, net, base)
        step("열린 포트·접속 검사")
        ls = _listeners()
        exposed = _exposed(ls)
        inbound = _inbound(ls)
        step("방화벽·DNS·와이파이 점검")
        fw, dns, wifi, prot = _firewall(), _dns(), _wifi(), _system_protection()
        ssh = _ssh_failures(ls)
        step("공유기 보안 점검")
        from . import router
        rinfo = router.probe()
        step("최근 공격 기록 확인")
        recent = guard.recent(24 * 7)

        # 위험도 판단
        risks: list[dict] = []
        add = lambda level, title, fix: risks.append({"level": level, "title": title, "fix": fix})  # noqa: E731
        risks += router.risks(rinfo)
        for w in spoof:
            add("high", w, "공유기에 직접 접속해 연결된 기기를 확인하고, 공유기 관리자 비밀번호와 와이파이 비밀번호를 바꾸세요.")
        attacks = [e for e in recent if e["kind"] == "jarvis_blocked"]
        if attacks:
            add("medium", f"최근 7일간 자비스 무단 접근 시도 {len(attacks)}건을 차단했습니다.",
                "차단돼서 피해는 없습니다. 반복되면 어떤 프로그램인지 확인하세요.")
        if ssh and ssh.get("failures_24h", 0) >= 5:
            add("high", f"SSH 로그인 실패 {ssh['failures_24h']}회 (무차별 대입 공격 의심)",
                "원격 로그인을 쓰지 않으면 시스템 설정 → 일반 → 공유에서 원격 로그인을 끄세요.")
        if fw.get("enabled") is False:
            danger = any(e["level"] in ("high", "medium") for e in exposed)
            add("high" if danger else "medium", "방화벽이 꺼져 있습니다.",
                "자비스에게 '방화벽 켜줘'라고 하거나, 시스템 설정 → 네트워크 → 방화벽에서 켜세요.")
        for e in exposed:
            if e["level"] in ("high", "medium"):
                add(e["level"], f"{e['what']} 포트({e['port']})가 네트워크에 열려 있습니다 ({e['process']}).",
                    "쓰지 않는 서비스면 끄세요. 필요하면 방화벽을 켜서 허용한 기기만 접속하게 하세요.")
        unknown_exp = [e for e in exposed if e["level"] == "low"]
        if unknown_exp:
            add("low", f"알 수 없는 프로그램이 포트를 열어 두었습니다: "
                       f"{', '.join(sorted({e['process'] for e in unknown_exp}))[:120]}",
                "모르는 프로그램이면 삭제를 고려하세요. 방화벽을 켜면 바깥 접근을 막을 수 있습니다.")
        for i in inbound:
            if i["from"] == "인터넷":
                add("medium", f"인터넷({i['remote']})에서 {i['process']}의 {i['local_port']}번 포트로 들어온 연결이 있습니다.",
                    "본인이 쓰는 서비스가 아니면 그 프로그램을 종료하세요.")
        for d in dns:
            if not d["trusted"]:
                add("medium", f"알 수 없는 DNS 서버({d['server']})를 쓰고 있습니다. DNS 변조 의심.",
                    "공유기나 네트워크 설정에서 DNS를 통신사 기본값이나 1.1.1.1로 바꾸세요.")
        if wifi.get("weak"):
            add("high", f"와이파이 암호화가 약합니다({wifi.get('security') or '없음'}).",
                "공유기 설정에서 WPA2나 WPA3로 바꾸세요. 공용 와이파이라면 민감한 작업을 피하세요.")
        new_devs = [d for d in devs if d["new"] and not d["trusted"]]
        if base["devices"] and new_devs:
            add("low", f"처음 보는 기기 {len(new_devs)}대가 네트워크에 있습니다.",
                "아는 기기면 '이 기기 신뢰해줘'라고 하세요. 모르는 기기면 와이파이 비밀번호를 바꾸세요.")
        for k, label in (("filevault", "디스크 암호화(FileVault)"), ("gatekeeper", "앱 검증(Gatekeeper)"),
                         ("sip", "시스템 무결성 보호(SIP)")):
            if prot.get(k) is False:
                add("medium", f"{label}가 꺼져 있습니다.", "시스템 설정에서 켜는 것을 권장합니다.")

        order = {"high": 0, "medium": 1, "low": 2}
        risks.sort(key=lambda r: order[r["level"]])
        intrusion = bool(spoof) or bool(ssh and ssh.get("failures_24h", 0) >= 5) or \
            any(i["from"] == "인터넷" for i in inbound)
        verdict = ("침입 징후 있음" if intrusion else
                   "주의 필요" if any(r["level"] == "high" for r in risks) else
                   "양호 (개선 권장 사항 있음)" if risks else "양호")

        # 처음 실행이면 지금 상태를 기준선으로 (이후 새 기기·변화 감지에 사용)
        first = not base["devices"]
        for d in devs:
            base["devices"].setdefault(d["mac"], {"first_seen": d["first_seen"], "name": d["name"],
                                                  "trusted": first or d["trusted"]})
        if net.get("gateway_mac"):
            base["gateway"].setdefault(net["gateway"], net["gateway_mac"])
        base["exposed"] = sorted({f"{e['port']}:{e['process']}" for e in exposed})
        _save(base)

        screen = {
            "verdict": verdict, "intrusion": intrusion, "network": net, "firewall": fw, "wifi": wifi,
            "dns": dns, "protection": prot, "ssh": ssh,
            "router": {k: rinfo.get(k) for k in ("vendor", "model", "default_password")},
            "devices": [{k: d[k] for k in ("ip", "name", "role", "trusted", "new", "random_mac")} for d in devs][:24],
            "exposed": exposed[:12], "inbound": inbound[:8], "risks": risks[:10],
            "blocked": [{"time": e["time"], "title": e["title"], "reason": e["detail"].get("reason", "")}
                        for e in attacks[-5:]],
            "first_run": first,
        }
        events.emit("security", kind="result", **screen)
        return {
            "verdict": verdict, "intrusion_signs": intrusion, "risks": risks,
            "devices_on_network": len(devs), "new_unknown_devices": [] if first else
            [{k: d[k] for k in ("ip", "name", "random_mac")} for d in new_devs],
            "exposed_ports": [{k: e[k] for k in ("port", "process", "what", "level")} for e in exposed],
            "inbound_connections": inbound, "firewall": fw, "wifi": wifi, "dns": dns, "os_protection": prot,
            "ssh": ssh, "router": rinfo, "blocked_attacks_on_jarvis_7d": len(attacks), "first_run_baseline_created": first,
            "collector": "ok" if SYSTEM != "Darwin" or _snapshot("stamp") is not None else
                     "missing: device/port data may be empty. JARVIS must be started with ./run.sh.",
        "limits": "Cannot see traffic between other devices or packet contents (needs the router or a "
                      "dedicated sensor). Monitoring continues every 3 minutes for new devices, router MAC "
                      "changes, newly exposed ports and attacks on JARVIS.",
            "hardening_available": "security_harden(['firewall','stealth']) turns on the macOS firewall and "
                                   "stealth mode (asks the user to confirm; macOS asks for the password).",
        }


@mcp.tool()
def security_events(hours: float = 168) -> list[dict] | str:
    """Security events JARVIS recorded (blocked attacks on JARVIS, new devices, router MAC changes, newly
    exposed ports...). Use for "공격 들어온 적 있어?", "어떤 공격이었어?"."""
    evs = guard.recent(hours, limit=40)
    if not evs:
        return f"No security events in the last {int(hours)} hours."
    return [{"time": e["time"], "severity": e["severity"], "title": e["title"], "detail": e["detail"]} for e in evs]


@mcp.tool()
def security_trust_device(ip: str, name: str = "") -> str:
    """Mark a device on the network as known/trusted (e.g. "그건 내 아이패드야")."""
    table = _arp()
    mac = table.get(ip)
    if not mac:
        return f"No device with IP {ip} in the network table. Run security_scan first."
    with _lock:
        b = _load()
        d = b["devices"].setdefault(mac, {"first_seen": time.strftime("%Y-%m-%d %H:%M")})
        d["trusted"] = True
        if name:
            d["name"] = name
        _save(b)
    return f"Trusted {ip} ({name or mac})."


@mcp.tool()
def security_harden(actions: list[str]) -> str:
    """Strengthen this computer's defenses. actions: 'firewall' (turn on the macOS firewall),
    'stealth' (don't answer pings/port scans), 'block_incoming' (block all incoming connections; may break
    AirDrop/screen sharing). Returns PENDING; after the user confirms, macOS shows its password dialog."""
    if SYSTEM != "Darwin":
        return "Only macOS is supported for now. On Windows, open Windows Security → Firewall & network protection."
    fw = "/usr/libexec/ApplicationFirewall/socketfilterfw"
    cmds = {"firewall": f"{fw} --setglobalstate on", "stealth": f"{fw} --setstealthmode on",
            "block_incoming": f"{fw} --setblockall on"}
    picked = [a for a in actions if a in cmds]
    if not picked:
        return f"Unknown actions {actions}. Use: {list(cmds)}."
    labels = {"firewall": "방화벽 켜기", "stealth": "스텔스 모드 켜기", "block_incoming": "들어오는 연결 모두 차단"}
    summary = ", ".join(labels[a] for a in picked)

    def run() -> str:
        script = " && ".join(cmds[a] for a in picked)
        r = subprocess.run(["osascript", "-e", f'do shell script "{script}" with administrator privileges'],
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            return f"Not applied: {r.stderr.strip()[:200] or 'cancelled'}."
        state = _firewall()
        guard.record("hardening", "info", f"방어 설정 적용: {summary}", {"firewall": state})
        return f"Applied: {summary}. Firewall now {state}."

    return confirm.propose(f"보안 강화: {summary} (확인 후 macOS가 암호를 묻습니다)", run)


# ── 상시 감시 (서버가 3분마다 호출) ─────────────────────────────
def monitor_tick() -> None:
    with _lock:
        base = _load()
        if not base["devices"]:
            return  # 아직 기준선 없음 → 첫 security_scan 이후부터 감시
        devs, net = _devices()
        for w in _spoof_check(devs, net, base):
            guard.record("arp_spoof", "high", "중간자 공격(ARP 스푸핑) 의심", {"reason": w}, dedupe_s=1800)
        for d in devs:
            if d["mac"] not in base["devices"]:
                guard.record("new_device", "low", "처음 보는 기기가 네트워크에 접속",
                             {"key": d["mac"], "ip": d["ip"], "name": d["name"],
                              "random_mac": d["random_mac"]}, dedupe_s=86400)
                base["devices"][d["mac"]] = {"first_seen": time.strftime("%Y-%m-%d %H:%M"), "name": d["name"],
                                             "trusted": False}
        ls = _listeners()
        exp = _exposed(ls)
        now_exp = {f"{e['port']}:{e['process']}" for e in exp}
        for e in exp:
            k = f"{e['port']}:{e['process']}"
            if base.get("exposed") and k not in base["exposed"] and e["level"] != "info":
                guard.record("new_exposed_port", "medium" if e["level"] in ("high", "medium") else "low",
                             "새 프로그램이 네트워크에 포트를 열었음",
                             {"key": k, "port": e["port"], "process": e["process"], "what": e["what"]}, dedupe_s=86400)
        base["exposed"] = sorted(now_exp)
        for i in _inbound(ls):
            if i["from"] == "인터넷":
                guard.record("inbound_internet", "medium", "인터넷에서 이 컴퓨터로 들어온 연결",
                             {"key": f"{i['remote']}:{i['local_port']}", **i}, dedupe_s=3600)
        _save(base)
