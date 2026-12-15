"""전체 보안 검사 ("전체 보안 검사해줘", "해킹당했는지 다 검사해줘").

여덟 영역을 동시에 검사하고 영역별 판정(ok / warn / alert / skip)과 근거를 돌려준다.
  1. 악성코드: XProtect 상태·탐지 기록, 자동 실행 항목(LaunchAgents/Daemons)의 서명, cron, 셸 설정 변조,
     구성 프로파일, hosts·프록시 변조, (설치돼 있으면) ClamAV 파일 검사
  2. 네트워크 패킷: 20초 표본 캡처(헤더만) → 의심 포트, 외부에서 들어온 연결, DNS 우회, 공유기 위장
  3. 보안 취약점: 대기 중인 보안 업데이트, 자동 보안 업데이트, 화면 잠금, 자동 로그인, 손님 계정 + 네트워크 점검 결과
  4. 위험 프로세스: 해킹·터널·채굴·원격 제어 프로그램 실행 여부, 임시 폴더에서 실행 중인 프로그램, 서명 없는 root 프로세스
  5. 해킹 도구 설치 여부: Homebrew·앱·PATH
  6. root 탈취 시도: sudo/su/sshd/권한 요청 실패 로그, 관리자 계정 변동, root 계정 활성화, 원격 로그인 기록
  7. 커널: 커널 패닉, 코드 서명 위반·AMFI 거부, Apple이 아닌 커널 확장·시스템 확장
  8. OS 로그: XProtect 탐지, Gatekeeper 차단, 최근 앱 충돌
읽기 전용이다. 아무것도 지우거나 바꾸지 않는다. 결과는 data/security/reports/audit-*.md 로 남는다.
"""

import getpass
import glob
import os
import platform
import plistlib
import re
import shutil
import subprocess
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .. import events, guard
from . import deepwatch, mcp, netguard

SYSTEM = platform.system()
HOME = Path.home()
REPORT_DIR = guard.SEC_DIR / "reports"
REPORT_DIR.mkdir(parents=True, exist_ok=True)

HACK_TOOLS = {
    # 이름: (설명, 위험도)
    "nmap": ("포트 스캐너", "low"), "masscan": ("대량 포트 스캐너", "low"), "zmap": ("대량 포트 스캐너", "low"),
    "hydra": ("비밀번호 대입 공격 도구", "medium"), "john": ("비밀번호 해독 도구", "medium"),
    "john-jumbo": ("비밀번호 해독 도구", "medium"), "hashcat": ("비밀번호 해독 도구", "medium"),
    "sqlmap": ("SQL 인젝션 공격 도구", "medium"), "metasploit": ("침투 테스트 프레임워크", "medium"),
    "msfconsole": ("침투 테스트 프레임워크", "medium"), "aircrack-ng": ("와이파이 크래킹 도구", "medium"),
    "nikto": ("웹 취약점 스캐너", "low"), "bettercap": ("네트워크 가로채기(MITM) 도구", "medium"),
    "ettercap": ("네트워크 가로채기(MITM) 도구", "medium"), "responder": ("인증 정보 탈취 도구", "medium"),
    "mitmproxy": ("통신 가로채기 프록시", "low"), "mitmdump": ("통신 가로채기 프록시", "low"),
    "gobuster": ("웹 경로 탐색 도구", "low"), "ffuf": ("웹 퍼저", "low"), "hping3": ("패킷 조작 도구", "low"),
    "hping": ("패킷 조작 도구", "low"), "socat": ("네트워크 중계 도구", "low"), "ncat": ("네트워크 중계 도구", "low"),
    "netcat": ("네트워크 중계 도구", "low"), "ngrok": ("외부 → 이 컴퓨터 터널", "medium"),
    "frpc": ("외부 → 이 컴퓨터 터널", "medium"), "frps": ("터널 서버", "medium"), "chisel": ("터널 도구", "medium"),
    "cloudflared": ("외부 → 이 컴퓨터 터널", "low"), "tor": ("익명 네트워크", "low"),
    "proxychains-ng": ("프록시 우회 도구", "low"), "proxychains4": ("프록시 우회 도구", "low"),
    "xmrig": ("암호화폐 채굴기", "high"), "minerd": ("암호화폐 채굴기", "high"), "cpuminer": ("암호화폐 채굴기", "high"),
    "sliver": ("원격 조종(C2) 프레임워크", "high"), "sliver-server": ("원격 조종(C2) 프레임워크", "high"),
    "wireshark": ("패킷 분석기", "low"), "burp-suite": ("웹 해킹 프록시", "low"), "charles": ("통신 가로채기 프록시", "low"),
    "radare2": ("리버스 엔지니어링 도구", "low"), "ghidra": ("리버스 엔지니어링 도구", "low"), "frida": ("앱 조작 도구", "low"),
}
HACK_APPS = {"wireshark": "wireshark", "burp suite": "burp-suite", "metasploit": "metasploit", "charles": "charles",
             "ghidra": "ghidra", "proxyman": "mitmproxy"}
REMOTE_APPS = ("anydesk", "teamviewer", "rustdesk", "splashtop", "screenconnect", "connectwise", "remotix",
               "chrome remote desktop", "remoting_host", "realvnc", "vncserver", "x11vnc")
# 악성코드·원격 조종에 자주 쓰이는 포트
BAD_PORTS = {4444: "Metasploit 기본 포트", 1337: "해커 관례 포트", 31337: "백도어 관례 포트", 6667: "IRC(봇넷 지휘)",
             6697: "IRC(봇넷 지휘)", 9001: "Tor 중계", 9030: "Tor 디렉터리", 3333: "채굴 풀", 5555: "채굴 풀·ADB",
             7777: "채굴 풀", 14444: "채굴 풀(Monero)", 45700: "채굴 풀(Monero)", 2323: "텔넷(봇넷)", 23: "텔넷"}
SUSPICIOUS_CMD = re.compile(r"curl[^|\n]*\|\s*(ba|z)?sh|wget[^|\n]*\|\s*(ba|z)?sh|base64\s+(-d|-D|--decode)|"
                            r"/dev/tcp/|nc\s+(-\w+\s+)*-e\s|osascript\s+-e\s.*do shell script|python\d?\s+-c\s.*socket",
                            re.I)
# 국내 금융·공공기관 보안 프로그램 (서명이 없거나 root로 도는 경우가 많다: 악성은 아니지만 공격 표면)
KR_SECURITY = {"softforum": "AnySign(공인인증서 보안)", "anysign": "AnySign(공인인증서 보안)", "innorix": "INNORIX(파일 전송)",
               "crossex": "CrossEX(금융 보안)", "wizvera": "Veraport(보안 프로그램 설치기)", "veraport": "Veraport(보안 프로그램 설치기)",
               "ahnlab": "AhnLab", "nprotect": "nProtect", "touchen": "TouchEn(키보드 보안)", "raon": "TouchEn(키보드 보안)",
               "magicline": "MagicLine(인증서)", "delfino": "Delfino(인증서)", "ipinside": "IPinside(접속 위치 확인)",
               "interezen": "IPinside(접속 위치 확인)", "kings": "KingsInfo", "xecure": "XecureWeb"}
PKG_PREFIX = ("/opt/homebrew/", "/usr/local/", str(HOME / ".local/"), str(HOME / ".cargo/"), str(HOME / "go/"))


def _kr(path: str) -> str | None:
    low = path.lower()
    return next((v for k, v in KR_SECURITY.items() if k in low), None)


TEMP_DIRS = ("/tmp/", "/private/tmp/", "/private/var/tmp/", "/var/tmp/", "/Users/Shared/")


def _sh(cmd: list[str], timeout: float = 30) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, errors="replace")
        return (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _f(level: str, title: str, detail: str = "") -> dict:
    return {"level": level, "title": title, "detail": detail}


def _section(sid: str, name: str, findings: list[dict], checked: list[str], note: str = "") -> dict:
    lv = {f["level"] for f in findings}
    status = "alert" if "high" in lv else "warn" if "medium" in lv else "ok"
    return {"id": sid, "name": name, "status": status, "findings": findings[:15], "checked": checked, "note": note}


def _skip(sid: str, name: str, why: str) -> dict:
    return {"id": sid, "name": name, "status": "skip", "findings": [], "checked": [], "note": why}


# ── 서명 확인 ────────────────────────────────────────────────────
_sig_cache: dict[str, dict] = {}


def _signature(path: str) -> dict:
    """codesign으로 서명자 확인. {'signed': bool, 'apple': bool, 'team': str, 'adhoc': bool}"""
    if path in _sig_cache:
        return _sig_cache[path]
    out = _sh(["/usr/bin/codesign", "-dv", "--verbose=2", path], timeout=10)
    info = {"signed": "not signed" not in out and "Authority=" in out or "Signature=adhoc" in out,
            "adhoc": "Signature=adhoc" in out,
            "apple": "Authority=Software Signing" in out or "Authority=Apple Mac OS Application Signing" in out
                     or "Platform identifier" in out,
            "team": (re.search(r"TeamIdentifier=(\S+)", out) or [None, ""])[1],
            "authority": (re.search(r"Authority=(.+)", out) or [None, ""])[1].strip(),
            "exists": os.path.exists(path)}
    _sig_cache[path] = info
    return info


def _sig_text(s: dict) -> str:
    if not s["exists"]:
        return "실행 파일 없음"
    if not s["signed"]:
        return "서명 없음"
    if s["adhoc"]:
        return "임시 서명(개발자 확인 불가)"
    return s["authority"] or f"서명됨 ({s['team']})"


# ── 시스템 로그 (한 번에 읽어 영역별로 나눈다: log show는 질의마다 1분 이상 걸린다) ──
def _read_logs(hours: float) -> dict[str, list[str]]:
    pred = ('process == "sudo" OR process == "su" OR process == "sshd" OR process == "sshd-session" '
            'OR (process == "authd" AND (eventMessage CONTAINS[c] "fail" OR eventMessage CONTAINS[c] "denied")) '
            'OR (sender == "kernel" AND (eventMessage CONTAINS[c] "panic" OR eventMessage CONTAINS[c] "code signature invalid" '
            'OR eventMessage CONTAINS "AMFI" OR eventMessage CONTAINS[c] "kext")) '
            'OR (subsystem BEGINSWITH "com.apple.XProtect" AND NOT eventMessage CONTAINS "xpc_activity") '
            'OR (process == "syspolicyd" AND (eventMessage CONTAINS[c] "malware" OR eventMessage CONTAINS[c] "blocked" '
            'OR eventMessage CONTAINS[c] "rejected"))')
    out = _sh(["/usr/bin/log", "show", "--last", f"{int(max(1, hours))}h", "--style", "compact",
               "--predicate", pred], timeout=240)
    groups: dict[str, list[str]] = {"auth": [], "kernel": [], "xprotect": [], "gatekeeper": []}
    for line in out.splitlines()[1:]:
        m = re.match(r"^\S+ \S+ \S+ (\S+?)\[", line)
        if not m:
            continue
        p = m.group(1)
        if p in ("sudo", "su", "sshd", "sshd-session", "authd"):
            groups["auth"].append(line)
        elif p == "kernel":
            groups["kernel"].append(line)
        elif p == "syspolicyd":
            groups["gatekeeper"].append(line)
        else:
            groups["xprotect"].append(line)
    groups["_ok"] = [str(bool(out))]
    return groups


def _msg(line: str) -> str:
    return re.sub(r"^\S+ (\S+) \S+ \S+ (\[[^\]]*\] )?", r"\1 ", line)[:160]


# ── 1. 악성코드 ─────────────────────────────────────────────────
def _persistence() -> tuple[list[dict], int]:
    found: list[dict] = []
    n = 0
    for d in (HOME / "Library/LaunchAgents", Path("/Library/LaunchAgents"), Path("/Library/LaunchDaemons")):
        for p in sorted(d.glob("*.plist")) if d.exists() else []:
            n += 1
            try:
                pl = plistlib.loads(p.read_bytes())
            except Exception:
                found.append(_f("medium", f"읽을 수 없는 자동 실행 항목: {p.name}", str(p)))
                continue
            args = pl.get("ProgramArguments") or []
            prog = pl.get("Program") or (args[0] if args else "")
            line = " ".join(str(a) for a in args) or prog
            if not prog:
                continue
            where = f"{p} → {line[:120]}"
            if SUSPICIOUS_CMD.search(line):
                found.append(_f("high", f"의심스러운 명령을 실행하는 자동 실행 항목: {p.name}", where))
                continue
            target = prog
            # 셸·파이썬으로 스크립트를 돌리면 그 스크립트 위치를 본다
            if Path(prog).name in ("sh", "bash", "zsh", "python", "python3", "osascript", "perl", "ruby", "node") and len(args) > 1:
                target = next((a for a in args[1:] if str(a).startswith("/")), prog)
            in_temp = any(str(target).startswith(t) for t in TEMP_DIRS) or "/." in str(target).replace(str(HOME) + "/.", "/")
            if not os.path.exists(target):
                continue  # 지워진 앱의 찌꺼기: 위험하지 않음
            sig = _signature(target) if not str(target).endswith((".sh", ".py", ".scpt", ".pl", ".rb", ".js")) else \
                {"signed": False, "adhoc": False, "apple": False, "team": "", "authority": "", "exists": True}
            kr = _kr(str(target)) or _kr(p.name)
            if in_temp:
                found.append(_f("high", f"임시·숨김 폴더의 프로그램을 자동 실행: {p.name}", f"{where} ({_sig_text(sig)})"))
            elif kr and (not sig["signed"] or sig["adhoc"]):
                found.append(_f("medium", f"서명 없는 국내 보안 프로그램이 자동 실행: {kr}",
                                f"{where} · 은행·공공 사이트용. 안 쓰면 삭제 권장 (서명 없이 {'관리자 권한으로 ' if d.name == 'LaunchDaemons' else ''}실행)"))
            elif str(target).startswith(PKG_PREFIX) and (not sig["signed"] or sig["adhoc"]):
                found.append(_f("low", f"패키지 관리자로 설치한 프로그램이 자동 실행: {p.name}", f"{where} · 직접 설치한 개발 도구라면 정상"))
            elif not sig["signed"] and d.name == "LaunchDaemons":
                found.append(_f("high", f"서명 없는 프로그램이 관리자 권한으로 자동 실행: {p.name}", where))
            elif not sig["signed"] or sig["adhoc"]:
                found.append(_f("medium", f"서명 없는 프로그램이 자동 실행: {p.name}", f"{where} ({_sig_text(sig)})"))
    return found, n


def _shell_profiles() -> list[dict]:
    out = []
    for name in (".zshrc", ".zprofile", ".zshenv", ".zlogin", ".bashrc", ".bash_profile", ".profile"):
        p = HOME / name
        if not p.exists():
            continue
        for i, line in enumerate(p.read_text(errors="replace").splitlines(), 1):
            if not line.lstrip().startswith("#") and SUSPICIOUS_CMD.search(line):
                out.append(_f("high", f"셸 설정에 의심스러운 명령: ~/{name} {i}번째 줄", line.strip()[:140]))
    cron = _sh(["/usr/bin/crontab", "-l"], timeout=5)
    for line in cron.splitlines():
        if line.strip() and not line.startswith("#") and "no crontab" not in line:
            lv = "high" if SUSPICIOUS_CMD.search(line) else "low"
            out.append(_f(lv, "예약 작업(cron) 등록됨" + (" — 의심스러운 명령" if lv == "high" else ""), line.strip()[:140]))
    return out


def _tampering() -> list[dict]:
    out = []
    hosts = Path("/etc/hosts").read_text(errors="replace") if Path("/etc/hosts").exists() else ""
    for line in hosts.splitlines():
        cols = line.split("#")[0].split()
        if len(cols) >= 2 and cols[0] not in ("127.0.0.1", "::1", "255.255.255.255", "fe80::1%lo0"):
            bad = any(k in " ".join(cols[1:]).lower() for k in ("apple", "google", "naver", "kakao", "bank", "microsoft", "icloud"))
            out.append(_f("high" if bad else "low", "hosts 파일이 주소를 바꿔 연결함" + (" (주요 사이트)" if bad else ""), line.strip()))
    px = _sh(["/usr/sbin/scutil", "--proxy"], timeout=5)
    for key, what in (("HTTPEnable", "웹 프록시"), ("HTTPSEnable", "보안 웹 프록시"), ("ProxyAutoConfigEnable", "자동 프록시(PAC)"),
                      ("SOCKSEnable", "SOCKS 프록시")):
        if re.search(rf"{key}\s*:\s*1", px):
            host = re.search(r"(HTTPSProxy|HTTPProxy|ProxyAutoConfigURLString|SOCKSProxy)\s*:\s*(\S+)", px)
            out.append(_f("medium", f"{what}가 켜져 있음: 모든 통신이 다른 곳을 거칠 수 있음", host.group(2) if host else ""))
    prof = _sh(["/usr/bin/profiles", "list"], timeout=10)
    ids = [i for i in re.findall(r"profileIdentifier:\s*(\S+)", prof) if not i.startswith("com.apple.ManagedSettings")]  # 스크린 타임
    if ids:
        out.append(_f("medium", f"구성 프로파일 {len(ids)}개 설치됨 (회사 관리용이 아니라면 확인 필요)", ", ".join(ids[:4])))
    return out


def _clamav() -> tuple[list[dict], str]:
    exe = shutil.which("clamscan") or next((p for p in ("/opt/homebrew/bin/clamscan", "/usr/local/bin/clamscan") if os.path.exists(p)), None)
    if not exe:
        return [], "파일 단위 백신(ClamAV)은 설치돼 있지 않아 XProtect 기록과 자동 실행 항목 위주로 검사했어요."
    targets = [str(HOME / d) for d in ("Downloads", "Desktop") if (HOME / d).exists()] + ["/tmp", "/Users/Shared"]
    out = _sh([exe, "-r", "-i", "--no-summary", "--max-filesize=100M", "--max-scansize=300M", *targets], timeout=600)
    hits = [l for l in out.splitlines() if l.endswith("FOUND")]
    return [_f("high", f"백신이 악성 파일 발견: {h.rsplit(':', 1)[1].replace('FOUND', '').strip()}", h.rsplit(":", 1)[0]) for h in hits], \
        f"ClamAV로 다운로드·바탕화면·임시 폴더를 검사했어요 ({len(hits)}건)."


def check_malware(logs: dict) -> dict:
    f: list[dict] = []
    xp = _sh(["/usr/bin/xprotect", "status"], timeout=10)
    ver = _sh(["/usr/bin/xprotect", "version"], timeout=10)
    if xp and "disabled" in xp.lower():
        f.append(_f("high", "macOS 기본 백신(XProtect) 검사가 꺼져 있음", xp.strip()))
    det = [l for l in logs.get("xprotect", []) if re.search(r"threat|detect|remediat|malware|infect", l, re.I)
           and not re.search(r"no threat|0 threats|status: (clean|ok)", l, re.I)]
    for l in det[:5]:
        f.append(_f("high", "XProtect가 악성코드를 탐지·처리한 기록", _msg(l)))
    pers, n = _persistence()
    f += pers + _shell_profiles() + _tampering()
    clam, note = _clamav()
    f += clam
    m = re.search(r"Version:\s*(\d+)", ver)
    return _section("malware", "악성코드", f,
                    [f"XProtect {'v' + m.group(1) if m else ''} 상태·탐지 기록", f"자동 실행 항목 {n}개 서명 확인",
                     "cron·셸 설정 변조", "hosts·프록시·구성 프로파일"], note)


# ── 2. 네트워크 패킷 ─────────────────────────────────────────────
_PKT = re.compile(r"^\d+\.\d+ IP6? (\S+?)\.(\d+) > (\S+?)\.(\d+): (tcp|UDP|udp)")


def _sample_capture(iface: str, seconds: int = 20) -> tuple[list[str], str]:
    """launchd로 짧게 캡처 (IDE·파이썬 아래에서는 macOS가 캡처를 막는다)."""
    d = deepwatch.DIR
    out, err, label = d / "sample.log", d / "sample.err", "com.jarvis.netsample"
    out.unlink(missing_ok=True)
    job = (f"/usr/sbin/tcpdump -n -tt -q -i {iface} -c 20000 'ip or arp' > '{out}' 2> '{err}' & P=$!; "
           f"sleep {seconds}; kill $P 2>/dev/null; /bin/launchctl remove {label}")
    _sh(["/bin/launchctl", "remove", label], timeout=5)
    _sh(["/bin/launchctl", "submit", "-l", label, "--", "/bin/sh", "-c", job], timeout=10)
    time.sleep(seconds + 2.5)
    _sh(["/bin/launchctl", "remove", label], timeout=5)
    lines = out.read_text(errors="replace").splitlines() if out.exists() else []
    out.unlink(missing_ok=True)
    return lines, (err.read_text(errors="replace")[-200:] if err.exists() else "")


def check_packets() -> dict:
    name = "네트워크 패킷"
    if SYSTEM != "Darwin":
        return _skip("packets", name, "패킷 분석은 아직 macOS에서만 돼요.")
    gw, iface = netguard._gateway()
    me, net = netguard._my_net(iface)
    if not iface or not me:
        return _skip("packets", name, "연결된 네트워크가 없어요.")
    if not deepwatch._bpf_ok():
        return _skip("packets", name, "이 Mac은 패킷을 보려면 관리자 권한이 필요해요. '관리자 감시 모드 켜줘'라고 하면 암호를 한 번 묻고 상시 분석해요.")
    secs = 20
    lines, err = _sample_capture(iface, secs)
    if not lines:
        return _skip("packets", name, f"패킷을 받지 못했어요. {err.strip()}")
    f: list[dict] = []
    dns_ok = {d["server"] for d in netguard._dns()} | {gw}
    peers: Counter = Counter()
    bad_hits: Counter = Counter()
    inbound: Counter = Counter()
    dns_other: Counter = Counter()
    plain: Counter = Counter()
    arp_gw: set[str] = set()
    lan = lambda ip: net is not None and _in(ip, net)  # noqa: E731
    for l in lines:
        if " ARP, Reply " in l:
            m = re.search(r"Reply (\S+) is-at (\S+)", l)
            if m and m.group(1) == gw:
                arp_gw.add(m.group(2).rstrip(","))
            continue
        m = _PKT.match(l)
        if not m:
            continue
        src, sport, dst, dport = m.group(1), int(m.group(2)), m.group(3), int(m.group(4))
        outbound = src == me
        peer, pport = (dst, dport) if outbound else (src, sport)
        if not lan(peer):
            peers[peer] += 1
        for port in (dport, sport):
            if port in BAD_PORTS and not lan(peer):
                bad_hits[(peer, port)] += 1
        if not outbound and dst == me and not lan(src) and dport < 49152 and sport not in (80, 443, 53, 123):
            inbound[(src, dport)] += 1
        if outbound and dport == 53 and dst not in dns_ok:
            dns_other[dst] += 1
        if outbound and dport in (21, 23, 110, 143) and not lan(dst):
            plain[dport] += 1
    for (peer, port), c in bad_hits.most_common(5):
        f.append(_f("high" if port in (4444, 1337, 31337, 6667, 6697, 3333, 14444, 45700) else "medium",
                    f"의심 포트 통신: {peer}:{port} ({BAD_PORTS[port]})", f"{c}개 패킷"))
    for (src, port), c in inbound.most_common(3):
        f.append(_f("medium", f"인터넷에서 이 컴퓨터 {port}번 포트로 들어온 연결", f"{src} · {c}개 패킷"))
    for srv, c in dns_other.most_common(3):
        f.append(_f("medium", f"설정과 다른 DNS 서버로 질의: {srv}", f"{c}회 (VPN·보안 앱이 아니라면 DNS 가로채기 의심)"))
    for port, c in plain.items():
        f.append(_f("low", f"암호화되지 않은 통신 사용 ({ {21: 'FTP', 23: '텔넷', 110: 'POP3', 143: 'IMAP'}[port] })", f"{c}개 패킷"))
    if len(arp_gw) > 1:
        f.append(_f("high", "공유기 주소에 여러 기기가 응답함 (공유기 위장·ARP 스푸핑 의심)", ", ".join(sorted(arp_gw))))
    elif arp_gw:
        base = netguard._load().get("gateway", {}).get(gw)
        if base and base not in arp_gw:
            f.append(_f("high", "공유기 하드웨어 주소가 기준과 다름 (공유기 위장 의심)", f"기준 {base} / 지금 {', '.join(arp_gw)}"))
    top = ", ".join(f"{p}({c})" for p, c in peers.most_common(5))
    deep = "관리자 감시 모드가 상시 분석 중이에요." if deepwatch.active() else ""
    return _section("packets", name, f, [f"{secs}초 동안 패킷 {len(lines)}개 (헤더만)", f"외부 통신 상대 {len(peers)}곳",
                                         "의심 포트·외부 유입·DNS 우회·공유기 위장"],
                    f"가장 많이 통신한 외부 주소: {top or '없음'}. {deep}".strip())


def _in(ip: str, net) -> bool:
    import ipaddress
    try:
        return ipaddress.ip_address(ip) in net
    except ValueError:
        return False


# ── 3. 보안 취약점 ───────────────────────────────────────────────
def check_vulns(scan: dict) -> dict:
    f: list[dict] = []
    checked = ["네트워크 점검(방화벽·와이파이·DNS·열린 포트·공유기)"]
    for r in scan.get("risks", []):
        f.append(_f(r["level"], r["title"], r.get("fix", "")))
    if SYSTEM == "Darwin":
        ver = _sh(["/usr/bin/sw_vers", "-productVersion"], timeout=5).strip()
        su = _sh(["/usr/sbin/softwareupdate", "-l"], timeout=150)
        checked += [f"macOS {ver} 업데이트", "자동 보안 업데이트", "화면 잠금·자동 로그인·손님 계정"]
        pend = re.findall(r"\* Label: (.+)", su)
        if pend:
            sec = [p for p in pend if re.search(r"security|보안|macOS|Rapid", p, re.I)]
            f.append(_f("high" if sec else "medium", f"설치하지 않은 업데이트 {len(pend)}개" + (" (보안 업데이트 포함)" if sec else ""),
                        ", ".join(pend[:4])))
        elif not su:
            f.append(_f("low", "업데이트 확인에 실패함 (인터넷 또는 시간 초과)", ""))
        prefs = _sh(["/usr/bin/defaults", "read", "/Library/Preferences/com.apple.SoftwareUpdate"], timeout=5)
        for key, what in (("CriticalUpdateInstall", "긴급 보안 패치 자동 설치"), ("ConfigDataInstall", "XProtect 백신 데이터 자동 설치"),
                          ("AutomaticCheckEnabled", "업데이트 자동 확인")):
            if re.search(rf"{key}\s*=\s*0", prefs):
                f.append(_f("high", f"{what}가 꺼져 있음", "시스템 설정 › 일반 › 소프트웨어 업데이트 › 자동 업데이트"))
        lw = _sh(["/usr/bin/defaults", "read", "/Library/Preferences/com.apple.loginwindow"], timeout=5)
        if re.search(r"autoLoginUser\s*=", lw):
            f.append(_f("medium", "자동 로그인이 켜져 있음 (누구나 켜기만 하면 접속)", "시스템 설정 › 사용자 및 그룹"))
        if re.search(r"GuestEnabled\s*=\s*1", lw):
            f.append(_f("low", "손님 계정이 켜져 있음", "시스템 설정 › 사용자 및 그룹"))
        lock = _sh(["/usr/sbin/sysadminctl", "-screenLock", "status"], timeout=5)
        if re.search(r"screenLock is off", lock):
            f.append(_f("medium", "잠자기 후 바로 암호를 묻지 않음", "시스템 설정 › 잠금 화면"))
        if shutil.which("brew"):
            od = _sh(["brew", "outdated", "--quiet"], timeout=60).split()
            crit = [p for p in od if re.match(r"(openssl|openssh|curl|libssh|gnutls|sudo|git$|python@|node$)", p)]
            if crit:
                f.append(_f("low", f"보안에 민감한 Homebrew 패키지가 오래됨: {', '.join(crit[:5])}", "brew upgrade"))
            checked.append("Homebrew 보안 패키지")
    elif SYSTEM == "Windows":
        mp = _sh(["powershell", "-NoProfile", "-Command",
                  "Get-MpComputerStatus | Select AntivirusEnabled,RealTimeProtectionEnabled,AntivirusSignatureAge | Format-List"], timeout=30)
        if re.search(r"RealTimeProtectionEnabled\s*:\s*False", mp):
            f.append(_f("high", "Windows Defender 실시간 보호가 꺼져 있음", ""))
        checked.append("Windows Defender")
    return _section("vulns", "보안 취약점", f, checked)


# ── 4. 위험 프로세스 ─────────────────────────────────────────────
def check_processes() -> dict:
    import psutil

    f: list[dict] = []
    n = 0
    root_odd: list[str] = []
    me = getpass.getuser()
    for p in psutil.process_iter(["pid", "name", "exe", "cmdline", "username"]):
        n += 1
        try:
            info = p.info
            name = (info["name"] or "").lower()
            exe = info["exe"] or ""
            cmd = " ".join(info["cmdline"] or [])[:200]
        except (psutil.Error, OSError):
            continue
        base = Path(exe).name.lower() if exe else name
        if base in HACK_TOOLS or name in HACK_TOOLS:
            what, lv = HACK_TOOLS.get(base) or HACK_TOOLS[name]
            if base in ("nc", "ncat", "netcat", "socat") and not re.search(r"\s-\w*[le]", cmd):
                lv = "low"
            f.append(_f("high" if lv in ("high", "medium") else "medium", f"실행 중: {base} ({what})", f"PID {info['pid']} · {cmd}"))
        elif base == "nc" and re.search(r"\s-\w*[le]", cmd):
            f.append(_f("high", "nc가 연결을 기다리는 중 (백도어 의심)", f"PID {info['pid']} · {cmd}"))
        if any(k in name or k in exe.lower() for k in REMOTE_APPS):
            f.append(_f("medium", f"원격 제어 프로그램 실행 중: {info['name']}", "직접 쓰는 게 아니라면 즉시 종료·삭제"))
        if exe and any(exe.startswith(t) for t in TEMP_DIRS):
            sig = _signature(exe)
            f.append(_f("high" if not sig["signed"] else "medium", f"임시 폴더에서 실행 중인 프로그램: {Path(exe).name}",
                        f"{exe} ({_sig_text(sig)})"))
        if info["username"] == "root" and exe and not exe.startswith(("/System/", "/usr/", "/sbin/", "/bin/", "/Library/Apple/",
                                                                      "/private/var/db/", "/Library/Developer/")):
            root_odd.append(exe)
    for exe in sorted(set(root_odd))[:40]:
        sig = _signature(exe)
        if not sig["signed"] or sig["adhoc"]:
            kr = _kr(exe)
            if kr:
                f.append(_f("medium", f"서명 없는 국내 보안 프로그램이 관리자(root) 권한으로 실행 중: {kr}",
                            f"{exe} · 은행·공공 사이트용. 안 쓰면 삭제 권장 (취약점이 생기면 공격 통로가 될 수 있음)"))
            else:
                f.append(_f("high", f"서명 없는 프로그램이 관리자(root) 권한으로 실행 중: {Path(exe).name}", exe))
    # 연결을 기다리는 프로그램 중 서명 없는 것
    for l in netguard._listeners():
        if l["host"] in ("127.0.0.1", "::1", "localhost"):
            continue
        try:
            exe = psutil.Process(l["pid"]).exe() if l["pid"] else ""
        except (psutil.Error, OSError):
            exe = ""
        if exe:
            sig = _signature(exe)
            if not sig["signed"]:
                f.append(_f("medium", f"서명 없는 프로그램이 외부 연결을 받는 중: {Path(exe).name}:{l['port']}", exe))
    return _section("procs", "위험 프로세스", f, [f"실행 중 프로세스 {n}개", "해킹·터널·채굴·원격 제어 프로그램",
                                                "임시 폴더 실행", f"제3자 root 프로세스 {len(set(root_odd))}개 서명", "외부 연결 받는 프로그램 서명"],
                    "" if root_odd else "")


# ── 5. 해킹 도구 설치 여부 ───────────────────────────────────────
def check_tools() -> dict:
    f: list[dict] = []
    found: dict[str, str] = {}
    if shutil.which("brew"):
        for flag in ("--formula", "--cask"):
            for pkg in _sh(["brew", "list", flag, "-1"], timeout=60).split():
                if pkg.lower() in HACK_TOOLS:
                    found[pkg.lower()] = f"Homebrew ({'앱' if flag == '--cask' else '명령어'})"
    for app in glob.glob("/Applications/*.app") + glob.glob(str(HOME / "Applications/*.app")):
        low = Path(app).stem.lower()
        for k, tool in HACK_APPS.items():
            if k in low:
                found.setdefault(tool, app)
    for d in os.environ.get("PATH", "").split(os.pathsep) + [str(HOME / "go/bin"), str(HOME / ".cargo/bin"), str(HOME / ".local/bin")]:
        for t in HACK_TOOLS:
            p = Path(d) / t
            if p.exists() and t not in found and t not in ("socat",):
                found[t] = str(p)
    for t, where in sorted(found.items()):
        what, lv = HACK_TOOLS[t]
        f.append(_f("medium" if lv == "high" else "low", f"{t} ({what}) 설치됨", f"{where} · 직접 설치한 게 아니라면 확인 필요"))
    return _section("tools", "해킹 도구 설치", f, ["Homebrew 패키지·앱", "응용 프로그램 폴더", "명령어 경로(PATH, go, cargo)"],
                    "이중 용도 도구는 보안 공부·개발에도 쓰여요. 직접 설치하지 않은 게 있으면 알려 주세요." if found else "")


# ── 6. root 탈취 시도 ────────────────────────────────────────────
def check_root(logs: dict) -> dict:
    f: list[dict] = []
    auth = logs.get("auth", [])
    sudo_bad = [l for l in auth if re.search(r"incorrect password|NOT in sudoers|authentication failure", l, re.I) and " sudo[" in l]
    su_bad = [l for l in auth if re.search(r"BAD SU|authentication failure|Sorry", l, re.I) and " su[" in l]
    ssh_bad = [l for l in auth if re.search(r"Failed password|Invalid user|authentication failure", l, re.I) and " sshd" in l]
    ssh_ok = [l for l in auth if re.search(r"Accepted (password|publickey|keyboard)", l) and " sshd" in l]
    authd_bad = [l for l in auth if " authd[" in l]
    if sudo_bad:
        f.append(_f("high" if len(sudo_bad) >= 5 else "medium", f"관리자 권한(sudo) 실패 {len(sudo_bad)}회", _msg(sudo_bad[-1])))
    if su_bad:
        f.append(_f("high", f"root 전환(su) 실패 {len(su_bad)}회", _msg(su_bad[-1])))
    if ssh_bad:
        f.append(_f("high" if len(ssh_bad) >= 10 else "medium", f"원격 로그인(SSH) 실패 {len(ssh_bad)}회 (비밀번호 대입 의심)", _msg(ssh_bad[-1])))
    if ssh_ok:
        f.append(_f("medium", f"원격 로그인(SSH) 성공 {len(ssh_ok)}회 — 본인이 아니면 침입", _msg(ssh_ok[-1])))
    if len(authd_bad) >= 10:
        f.append(_f("medium", f"권한 요청 실패·거부 {len(authd_bad)}회", _msg(authd_bad[-1])))
    if SYSTEM == "Darwin":
        admins = re.findall(r"\S+", _sh(["/usr/bin/dscl", ".", "-read", "/Groups/admin", "GroupMembership"], timeout=5).split(":", 1)[-1])
        base = netguard._load()
        known = set(base.get("admins", []))
        new_admin = [a for a in admins if known and a not in known]
        if new_admin:
            f.append(_f("high", f"새 관리자 계정: {', '.join(new_admin)}", "직접 만든 계정이 아니라면 즉시 삭제"))
        if not known and admins:
            base["admins"] = admins
            netguard._save(base)
        root_auth = _sh(["/usr/bin/dscl", ".", "-read", "/Users/root", "AuthenticationAuthority"], timeout=5)
        if "AuthenticationAuthority:" in root_auth and "No such key" not in root_auth:
            f.append(_f("medium", "root 계정이 활성화돼 있음", "디렉터리 유틸리티 › root 사용자 비활성화"))
        for p in (Path("/etc/sudoers"), *Path("/etc/sudoers.d").glob("*")):
            try:
                if time.time() - p.stat().st_mtime < 7 * 86400:
                    f.append(_f("high", f"관리자 권한 설정이 최근 7일 안에 바뀜: {p}", time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime))))
            except OSError:
                pass
        remote = [l for l in _sh(["/usr/bin/last", "-50"], timeout=5).splitlines()
                  if re.search(r"\s(\d+\.\d+\.\d+\.\d+|[\w.-]+\.\w+)\s", l) and not l.startswith(("reboot", "shutdown", "wtmp"))]
        if remote:
            f.append(_f("medium", f"원격 접속 기록 {len(remote)}건", remote[0][:120]))
        checked = [f"sudo·su·SSH·권한 요청 로그 ({len(auth)}줄)", f"관리자 계정 {len(admins)}개", "root 계정·sudoers 변경", "원격 로그인 기록"]
    else:
        checked = ["로그 (macOS 전용)"]
    return _section("root", "root 탈취 시도", f, checked,
                    "" if logs.get("_ok", ["False"])[0] == "True" else "시스템 로그를 읽지 못해 계정 상태 위주로 검사했어요.")


# ── 7. 커널 ──────────────────────────────────────────────────────
def check_kernel(logs: dict) -> dict:
    f: list[dict] = []
    k = logs.get("kernel", [])
    panics = [p for p in glob.glob("/Library/Logs/DiagnosticReports/*.panic") + glob.glob("/Library/Logs/DiagnosticReports/panic-full-*")
              if time.time() - os.path.getmtime(p) < 7 * 86400]
    if panics:
        f.append(_f("medium", f"최근 7일 커널 패닉(강제 재시작) {len(panics)}회", Path(sorted(panics)[-1]).name))
    sig = [l for l in k if re.search(r"code signature invalid|AMFI", l, re.I)]
    if sig:
        progs = Counter(re.findall(r"(?:for|process|path)\s+'?([/\w.\- ]+?)'?\s", " ".join(sig)))
        f.append(_f("medium" if len(sig) >= 5 else "low", f"코드 서명 위반·실행 거부 {len(sig)}건 (변조된 프로그램 실행 시도일 수 있음)",
                    _msg(sig[-1])))
    kp = [l for l in k if "panic" in l.lower() and "EXT_PANICLOG" not in l]
    if kp and not panics:
        f.append(_f("low", f"커널 패닉 관련 기록 {len(kp)}건", _msg(kp[-1])))
    third = []
    if SYSTEM == "Darwin":
        third = [l.split()[-1] if l.split() else l for l in _sh(["/usr/bin/kmutil", "showloaded", "--list-only"], timeout=30).splitlines()
                 if l.strip() and "com.apple" not in l and not l.startswith("No variant")]
        third = [t for t in third if re.match(r"^[\w.-]+$", t) and "." in t]
        for t in third[:5]:
            f.append(_f("low", f"Apple이 아닌 커널 확장 로드됨: {t}", "설치한 장치·보안 프로그램의 것이 아니라면 확인"))
        sx = _sh(["/usr/bin/systemextensionsctl", "list"], timeout=15)
        ext = [l for l in sx.splitlines() if "[activated enabled]" in l]
        if ext:
            names = [re.sub(r"\s+", " ", l.split("\t")[-2] if "\t" in l else l).strip()[:60] for l in ext]
            f.append(_f("low", f"시스템 확장 {len(ext)}개 활성화 (네트워크·보안 필터 포함 가능)", "; ".join(names[:4])))
    return _section("kernel", "커널", f, [f"커널 로그 ({len(k)}줄)", "커널 패닉 보고서", f"제3자 커널 확장 {len(third)}개", "시스템 확장"])


# ── 8. OS 로그 ───────────────────────────────────────────────────
def check_oslogs(logs: dict) -> dict:
    f: list[dict] = []
    gk = logs.get("gatekeeper", [])
    blocked = [l for l in gk if re.search(r"malware|blocked|rejected", l, re.I)]
    if blocked:
        f.append(_f("medium", f"Gatekeeper가 앱·파일 실행을 막은 기록 {len(blocked)}건", _msg(blocked[-1])))
    xp = logs.get("xprotect", [])
    rem = [l for l in xp if re.search(r"remediat|threat|detect", l, re.I) and not re.search(r"no threat|0 threat", l, re.I)]
    if rem:
        f.append(_f("high", f"XProtect 처리 기록 {len(rem)}건", _msg(rem[-1])))
    crashes = [p for d in (HOME / "Library/Logs/DiagnosticReports", Path("/Library/Logs/DiagnosticReports"))
               for p in glob.glob(str(d / "*.ips")) if time.time() - os.path.getmtime(p) < 86400]
    apps = Counter(Path(p).name.split("-")[0] for p in crashes)
    if crashes:
        top = ", ".join(f"{a}({c})" for a, c in apps.most_common(4))
        f.append(_f("low" if len(crashes) < 10 else "medium", f"최근 24시간 프로그램 충돌 {len(crashes)}건", top))
    return _section("oslogs", "OS 로그", f, [f"XProtect 기록 {len(xp)}줄", f"Gatekeeper 기록 {len(gk)}줄", "충돌 보고서"])


# ── 전체 실행 ───────────────────────────────────────────────────
def run_audit(hours: float = 24, emit: bool = True) -> dict:
    t0 = time.time()
    step = (lambda s: events.emit("security", kind="step", label=s)) if emit else (lambda s: None)  # noqa: E731
    if emit:
        events.emit("security", kind="audit_start")
    sections: list[dict] = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        logs_f = ex.submit(_read_logs, hours) if SYSTEM == "Darwin" else None
        step("네트워크 점검")
        scan_f = ex.submit(netguard.security_scan)
        pk_f = ex.submit(check_packets)
        pr_f = ex.submit(check_processes)
        tl_f = ex.submit(check_tools)
        step("시스템 로그·패킷 수집 중 (1~2분)")
        scan = scan_f.result()
        vu_f = ex.submit(check_vulns, scan)
        logs = logs_f.result() if logs_f else {}
        step("악성코드 검사")
        mal = check_malware(logs)
        step("로그 분석")
        for fn, label in ((lambda: mal, ""), (lambda: pk_f.result(), "패킷 분석"), (lambda: vu_f.result(), "취약점 확인"),
                          (lambda: pr_f.result(), ""), (lambda: tl_f.result(), ""), (lambda: check_root(logs), ""),
                          (lambda: check_kernel(logs), ""), (lambda: check_oslogs(logs), "")):
            if label:
                step(label)
            try:
                sec = fn()
            except Exception as e:  # 한 영역이 실패해도 나머지는 보고
                sec = {"id": "?", "name": label or "검사", "status": "skip", "findings": [], "checked": [], "note": f"오류: {e}"}
            sections.append(sec)
            if emit:
                events.emit("security", kind="audit_section", section=sec)
    order = {"alert": 0, "warn": 1, "ok": 2, "skip": 3}
    sts = [s["status"] for s in sections]
    verdict = "위험" if "alert" in sts else "주의" if "warn" in sts else "안전"
    high = [dict(f, area=s["name"]) for s in sections for f in s["findings"] if f["level"] == "high"]
    med = [dict(f, area=s["name"]) for s in sections for f in s["findings"] if f["level"] == "medium"]
    for h in high:
        guard.record("audit", "high", h["title"], {"reason": h["detail"][:200], "area": h["area"]}, dedupe_s=3600)
    stamp = time.strftime("%Y-%m-%d-%H%M")
    md = [f"# 전체 보안 검사 {stamp}", "", f"**판정:** {verdict} · 위험 {len(high)} · 주의 {len(med)} · {int(time.time() - t0)}초", ""]
    for s in sorted(sections, key=lambda s: order[s["status"]]):
        md += [f"## {s['name']} — {s['status']}", "", "검사: " + ", ".join(s["checked"])]
        md += [f"- [{x['level']}] {x['title']} — {x['detail']}" for x in s["findings"]] or ["- 이상 없음"]
        if s["note"]:
            md.append(f"> {s['note']}")
        md.append("")
    path = REPORT_DIR / f"audit-{stamp}.md"
    path.write_text("\n".join(md), encoding="utf-8")
    result = {"verdict": verdict, "high": len(high), "medium": len(med), "seconds": int(time.time() - t0),
              "sections": [{k: s[k] for k in ("name", "status", "findings", "checked", "note")} for s in sections],
              "saved": str(path)}
    if emit:
        events.emit("security", kind="audit_result", verdict=verdict, high=len(high), medium=len(med),
                    sections=[{k: s[k] for k in ("id", "name", "status", "findings", "note")} for s in sections])
    return result


@mcp.tool()
def security_full_audit(hours: float = 24) -> dict:
    """Full security inspection of this computer — use when the user asks to check everything / for hacking /
    malware / vulnerabilities / logs ("전체 보안 검사해줘", "해킹당했는지 검사해줘", "악성코드 검사", "커널 로그 봐줘").
    Read-only. Covers 8 areas at once: malware (XProtect, auto-start items + code signatures, cron, shell profile
    tampering, hosts/proxy/profiles, ClamAV if installed), network packet sample (20s, headers only), security
    vulnerabilities (pending updates, auto security updates, screen lock, network risks), dangerous running processes
    (hacking/tunnel/miner/remote-control, temp-folder or unsigned root processes), installed hacking tools, root
    takeover attempts (sudo/su/SSH/authorization failures, admin account changes, root enabled, remote logins),
    kernel (panics, code-signing violations, third-party kexts/system extensions), OS logs (XProtect, Gatekeeper,
    crashes). Takes 1–3 minutes; the screen shows progress — say "검사를 시작할게요, 1~2분 걸려요" first.
    hours: how far back to read logs (default 24). Report: overall verdict, then the high/medium findings by area
    with what to do; say clearly what was NOT checked (skip notes). Never claim "완전히 안전" — say what was checked.
    The user can ask for a PDF of the result (pdf_create)."""
    return run_audit(hours)
