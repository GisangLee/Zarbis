"""안드로이드 휴대폰 점검·앱 제어 (무선 디버깅 + adb).

- 연결: 휴대폰 개발자 옵션 › 무선 디버깅으로 이 Mac과 한 번 페어링하면, 그 뒤로는 같은 와이파이에서 자동으로 붙는다.
- adb 서버는 service.sh가 JARVIS.app 밖의 launchd 작업(com.jarvis.adb)으로 띄운다. 여기서는 adb 클라이언트로 말만 건다.
- 루트 권한 없이 'shell' 권한으로 할 수 있는 것만 한다: 설정·권한·앱 목록 읽기, 앱 열기·멈추기·끄기·지우기.
- 지우기·끄기·권한 빼기는 confirm.propose로 확인을 받은 뒤 실행한다.
- 등록한 휴대폰 한 대(data/android.json의 serial)에만 명령한다.
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import date
from pathlib import Path

from . import confirm, mcp

ADB = shutil.which("adb") or "/opt/homebrew/bin/adb"
STATE = Path(__file__).resolve().parents[2] / "data" / "android.json"

# 정식 스토어 (이 밖에서 설치된 앱 = 출처 불명)
TRUSTED_INSTALLERS = {
    "com.android.vending",                 # Google Play
    "com.sec.android.app.samsungapps",     # Galaxy Store
    "com.samsung.android.app.updatecenter",
    "com.google.android.packageinstaller",  # 시스템 설치 관리자로 들어온 업데이트
    "com.google.android.feedback",
    "com.sec.android.easyMover",           # 삼성 스마트 스위치 (예전 폰에서 옮겨 온 앱)
    "com.kt.olleh.storefront",             # KT 원스토어/통신사 앱
    "com.skt.skaf.A000Z00040",             # 원스토어
    "com.skt.skaf.OA00018282",
    "com.lguplus.appstore",
}
RISKY_PERMS = {
    "android.permission.READ_SMS": "문자 읽기",
    "android.permission.RECEIVE_SMS": "문자 받기",
    "android.permission.SEND_SMS": "문자 보내기",
    "android.permission.READ_CALL_LOG": "통화 기록 읽기",
    "android.permission.PROCESS_OUTGOING_CALLS": "발신 전화 가로채기",
    "android.permission.RECORD_AUDIO": "마이크",
    "android.permission.CAMERA": "카메라",
    "android.permission.ACCESS_BACKGROUND_LOCATION": "백그라운드 위치",
    "android.permission.READ_CONTACTS": "연락처",
}


def _load() -> dict:
    try:
        return json.loads(STATE.read_text())
    except Exception:
        return {}


def _save(d: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(d, ensure_ascii=False, indent=1))
    STATE.chmod(0o600)


def _run(args: list[str], timeout: float = 20) -> tuple[int, str]:
    try:
        p = subprocess.run([ADB, *args], capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except FileNotFoundError:
        return 127, "adb가 설치돼 있지 않음"
    except subprocess.TimeoutExpired:
        return 124, "응답 시간 초과"


def _devices() -> list[str]:
    _, out = _run(["devices"], 10)
    return [l.split("\t")[0] for l in out.splitlines()[1:] if l.endswith("\tdevice")]


_last_scan = 0.0


def _open_ports(host: str, lo: int = 30000, hi: int = 50000) -> list[int]:
    import asyncio

    async def probe(p, sem, hits):
        async with sem:
            try:
                _, w = await asyncio.wait_for(asyncio.open_connection(host, p), 1.5)
                w.close()
                hits.append(p)
            except Exception:
                pass

    async def main():
        sem, hits = asyncio.Semaphore(800), []
        await asyncio.gather(*(probe(p, sem, hits) for p in range(lo, hi)))
        return sorted(hits)

    try:
        return asyncio.run(main())
    except RuntimeError:  # 이미 이벤트 루프 안
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(1) as ex:
            return ex.submit(lambda: asyncio.run(main())).result()


TS_IP = os.environ.get("JARVIS_PHONE_TAILSCALE_IP", "").strip()  # 휴대폰 Tailscale 주소 (선택)


def _candidate_hosts(saved: str) -> list[str]:
    """휴대폰 와이파이 주소는 공유기가 바꿀 수 있다 → 저장된 주소 + Tailscale이 아는 지금 와이파이 주소 + Tailscale 주소."""
    hosts = [saved]
    try:
        st = json.loads(subprocess.run(["/Applications/Tailscale.app/Contents/MacOS/Tailscale", "status", "--json"],
                                       capture_output=True, text=True, timeout=10).stdout)
        for peer in (st.get("Peer") or {}).values():
            if TS_IP and TS_IP in (peer.get("TailscaleIPs") or []) and peer.get("CurAddr"):
                hosts.append(peer["CurAddr"].rsplit(":", 1)[0])
    except Exception:
        pass
    if TS_IP:
        hosts.append(TS_IP)
    return list(dict.fromkeys(h for h in hosts if h))


def _phone_home() -> bool:
    """휴대폰이 집 와이파이에 있을 때만 포트를 다시 찾는다 (밖이면 무선 디버깅이 꺼져 있어 헛수고)."""
    try:
        from .. import presence
        return presence.status().get("state") != "away"
    except Exception:
        return True


def _serial() -> str | None:
    """등록한 휴대폰이 연결돼 있으면 그 serial. 다른 기기는 쓰지 않는다."""
    want = _load().get("serial")
    devs = _devices()
    if not want:
        return None
    for d in devs:
        if d == want or d.startswith(want.split("._adb")[0]):
            return d
    if ":" in want and "._adb" not in want:
        _run(["connect", want], 8)
        if want in _devices():
            return want
        # 무선 디버깅을 껐다 켜면 포트가 바뀐다 → 같은 주소에서 새 포트를 찾아 다시 붙는다 (2분에 한 번만)
        global _last_scan
        if time.time() - _last_scan > 600 and _phone_home():
            _last_scan = time.time()
            for addr in (f"{h}:{p}" for h in _candidate_hosts(want.rsplit(":", 1)[0]) for p in _open_ports(h)):
                _run(["connect", addr], 6)
                if addr in _devices():
                    if _run(["-s", addr, "shell", "getprop ro.serialno"], 8)[1] == _load().get("serial_no"):
                        _save({**_load(), "serial": addr, "addr": addr})
                        return addr
                    _run(["disconnect", addr], 5)
    # 포트가 바뀌었을 수 있음: mDNS로 다시 찾아 연결
    _, out = _run(["mdns", "services"], 8)
    for line in out.splitlines():
        if "_adb-tls-connect" in line and want.split("._adb")[0] in line:
            addr = line.split()[-1]
            _run(["connect", addr], 10)
            if addr in _devices():
                return addr
    return None


def _sh(cmd: str, timeout: float = 25) -> str:
    s = _serial()
    if not s:
        raise RuntimeError("not connected")
    code, out = _run(["-s", s, "shell", cmd], timeout)
    return out


def _not_connected() -> str:
    if not _load().get("serial"):
        return ("휴대폰이 아직 등록되지 않았어요. 휴대폰 설정 › 개발자 옵션 › 무선 디버깅을 켜고 "
                "'페어링 코드로 기기 페어링'에 나오는 IP 주소·포트와 여섯 자리 코드를 알려 주시면 연결해요.")
    return ("휴대폰에 연결되지 않아요. 휴대폰이 집 와이파이에 있고 개발자 옵션 › 무선 디버깅이 켜져 있는지 확인해 주세요. "
            "삼성 '자동 차단'이 켜져 있으면 무선 디버깅이 꺼질 수 있어요.")


@mcp.tool()
def android_pair(pair_address: str, code: str, connect_address: str = "") -> str:
    """Pair JARVIS with the owner's Android phone over Wireless debugging (one-time).
    pair_address: 'IP:port' shown under 'Pair device with pairing code'; code: the 6-digit code.
    connect_address: optional 'IP:port' shown on the Wireless debugging main screen."""
    code = re.sub(r"\D", "", code)
    rc, out = _run(["pair", pair_address.strip(), code], 30)
    if "Successfully paired" not in out:
        return f"페어링 실패: {out[-200:]}"
    guid = re.search(r"\[guid=([^\]]+)\]", out)
    time.sleep(2)
    target = connect_address.strip()
    if not target:
        _, ms = _run(["mdns", "services"], 8)
        for line in ms.splitlines():
            if "_adb-tls-connect" in line and (not guid or guid.group(1).replace("adb-", "") in line):
                target = line.split()[-1]
                break
    if target:
        _run(["connect", target], 10)
    devs = _devices()
    serial = next((d for d in devs if (target and d == target) or (guid and guid.group(1) in d)), None)
    if not serial and len(devs) == 1:
        serial = devs[0]
    if not serial:
        return "페어링은 됐지만 연결은 안 됐어요. 무선 디버깅 첫 화면의 'IP 주소 및 포트'를 알려 주세요."
    # 다음부터 포트가 바뀌어도 찾도록 mDNS 이름(guid)으로 기억
    model = _run(["-s", serial, "shell", "getprop ro.product.model"], 10)[1]
    _save({"serial": (guid.group(1) if guid else serial), "addr": serial, "model": model, "paired_at": time.time()})
    return f"연결 완료: {model}"


@mcp.tool()
def android_connect(address: str) -> str:
    """Connect to the owner's already-paired Android phone. address: 'IP:port' shown on the Wireless debugging
    main screen (not the pairing port). Registers the phone the first time."""
    address = address.strip()
    rc, out = _run(["connect", address], 15)
    if address not in _devices():
        return f"연결 실패: {out[-200:]}. 무선 디버깅이 켜져 있고 페어링이 끝났는지 확인해 주세요."
    st = _load()
    serial_no = _run(["-s", address, "shell", "getprop ro.serialno"], 10)[1]
    if st.get("serial_no") and st["serial_no"] != serial_no:
        _run(["disconnect", address], 5)
        return "등록된 휴대폰이 아니라서 연결을 끊었어요."
    model = _run(["-s", address, "shell", "getprop ro.product.model"], 10)[1]
    _save({**st, "serial": address, "addr": address, "serial_no": serial_no, "model": model,
           "paired_at": st.get("paired_at", time.time())})
    return f"연결 완료: {model}"


@mcp.tool()
def android_status() -> dict | str:
    """Quick status of the owner's Android phone: connection, battery, storage, Android version."""
    if not _serial():
        return _not_connected()
    bat = _sh("dumpsys battery")
    g = lambda k: (re.search(rf"^\s*{k}: (.+)$", bat, re.M) or [None, ""])[1]
    df = _sh("df -k /data").splitlines()[-1].split()
    return {
        "model": _sh("getprop ro.product.model"),
        "android": _sh("getprop ro.build.version.release"),
        "battery_pct": g("level"), "charging": g("AC powered") == "true" or g("USB powered") == "true" or g("Wireless powered") == "true",
        "battery_temp_c": int(g("temperature") or 0) / 10,
        "storage_free_gb": round(int(df[3]) / 1048576, 1), "storage_total_gb": round(int(df[1]) / 1048576, 1),
    }


def _third_party() -> dict[str, str]:
    """{package: installer}"""
    out = _sh("pm list packages -3 -i", 30)
    apps = {}
    for line in out.splitlines():
        m = re.match(r"package:(\S+)\s+installer=(\S+)", line)
        if m:
            apps[m.group(1)] = m.group(2)
    return apps


def _granted_risky(apps: set[str]) -> dict[str, list[str]]:
    dump = _sh("dumpsys package packages", 60)
    res: dict[str, list[str]] = {}
    for block in re.split(r"\n  Package \[", dump):
        m = re.match(r"([^\]]+)\]", block)
        if not m or m.group(1) not in apps:
            continue
        got = [RISKY_PERMS[p] for p in RISKY_PERMS if re.search(rf"{re.escape(p)}: granted=true", block)]
        if got:
            res[m.group(1)] = got
    return res


def _components(raw: str) -> list[str]:
    raw = raw.strip()
    if not raw or raw == "null":
        return []
    return sorted({c.split("/")[0] for c in raw.split(":") if c})


@mcp.tool()
def android_security_check(scan_apks: bool = True) -> dict | str:
    """Full security check of the owner's Android phone: security patch age, apps installed outside the stores,
    apps allowed to install other apps, accessibility services, device admins, notification listeners,
    risky permissions (SMS, call log, mic, camera, background location), Play Protect, encryption, proxy/DNS,
    developer options. scan_apks: also virus-scan APKs of apps installed outside the stores with ClamAV."""
    if not _serial():
        return _not_connected()
    findings: list[dict] = []

    def add(sev: str, title: str, detail=""):
        findings.append({"severity": sev, "title": title, "detail": detail})

    info = {"model": _sh("getprop ro.product.model"), "android": _sh("getprop ro.build.version.release"),
            "one_ui": _sh("getprop ro.build.version.oneui")}
    patch = _sh("getprop ro.build.version.security_patch")
    info["security_patch"] = patch
    try:
        age = (date.today() - date.fromisoformat(patch)).days
        if age > 120:
            add("위험", f"보안 패치가 {age}일 지남 ({patch})", "설정 › 소프트웨어 업데이트")
        elif age > 60:
            add("주의", f"보안 패치가 {age}일 지남 ({patch})", "설정 › 소프트웨어 업데이트")
    except ValueError:
        pass

    apps = _third_party()
    info["third_party_apps"] = len(apps)
    sideloaded = {p: i for p, i in apps.items() if (i in ("null", "") or i not in TRUSTED_INSTALLERS)
                  and not (p.startswith("org.chromium.webapk.") and i == "com.android.chrome")}  # 홈 화면에 추가한 웹앱
    if sideloaded:
        add("주의", f"스토어 밖에서 설치된 앱 {len(sideloaded)}개",
            [f"{p} (설치: {'알 수 없음' if i in ('null', '') else i})" for p, i in sorted(sideloaded.items())])

    can_install = [l.split()[0] for l in _sh("appops query-op REQUEST_INSTALL_PACKAGES allow").splitlines()
                   if l and not l.startswith("No ")]
    can_install = [p for p in can_install if p in apps]
    if can_install:
        add("주의", "다른 앱을 설치할 수 있게 허용된 앱", can_install)

    acc = _components(_sh("settings get secure enabled_accessibility_services"))
    acc_3p = [p for p in acc if p in apps]
    if acc_3p:
        add("위험", "접근성 권한(화면 읽기·대신 누르기)을 가진 앱", acc_3p)

    admins = sorted(set(re.findall(r"ComponentInfo\{([^/]+)/", _sh("dumpsys device_policy | grep -A1 'Enabled Device Admins' ; dumpsys device_policy | grep 'admin='"))))
    admins_3p = [p for p in admins if p in apps]
    if admins_3p:
        add("위험", "기기 관리자 권한을 가진 앱 (지우기 어려움)", admins_3p)

    nl = [p for p in _components(_sh("settings get secure enabled_notification_listeners")) if p in apps]
    if nl:
        add("정보", "알림 내용을 읽을 수 있는 앱", nl)

    overlay = [l.split()[0] for l in _sh("appops query-op SYSTEM_ALERT_WINDOW allow").splitlines()
               if l and not l.startswith("No ") and l.split()[0] in apps]
    if overlay:
        add("정보", "다른 앱 위에 화면을 띄울 수 있는 앱", overlay)

    risky = _granted_risky(set(apps))
    sms = {p: v for p, v in risky.items() if any("문자" in x or "통화" in x for x in v)}
    if sms:
        add("주의", "문자·통화 기록 권한을 가진 앱", [f"{p}: {', '.join(v)}" for p, v in sorted(sms.items())])
    info["apps_with_risky_permissions"] = {p: v for p, v in sorted(risky.items())}

    if _sh("settings get global package_verifier_user_consent") == "-1" or _sh("settings get global package_verifier_enable") == "0":
        add("위험", "Play 프로텍트가 꺼져 있음", "Play 스토어 › 프로필 › Play 프로텍트")
    if _sh("getprop ro.crypto.state") not in ("encrypted", ""):
        add("위험", "저장소가 암호화되지 않음")
    proxy = _sh("settings get global http_proxy")
    if proxy not in ("null", "", ":0"):
        add("위험", f"프록시가 설정돼 있음 ({proxy}) — 통신 가로채기에 쓰일 수 있음")
    dns = _sh("settings get global private_dns_mode")
    info["private_dns"] = dns + ((" " + _sh("settings get global private_dns_specifier")) if dns == "hostname" else "")
    if _sh("settings get global adb_enabled") == "1" or _sh("settings get global adb_wifi_enabled") == "1":
        add("정보", "개발자 옵션·디버깅이 켜져 있음 (자비스 점검용). 밖에서는 무선 디버깅을 꺼 두세요.")

    if scan_apks and sideloaded and (shutil.which("clamscan") or Path("/opt/homebrew/bin/clamscan").exists()):
        info["apk_scan"] = _scan_apks(list(sideloaded)[:10])
        bad = [r for r in info["apk_scan"] if r.get("infected")]
        if bad:
            add("위험", "악성코드가 발견된 앱", [f"{r['package']}: {r['infected']}" for r in bad])

    order = {"위험": 0, "주의": 1, "정보": 2}
    findings.sort(key=lambda f: order[f["severity"]])
    _save({**_load(), "last_check": {"ts": time.time(), "findings": findings}})
    return {"device": info, "findings": findings,
            "summary": f"위험 {sum(f['severity']=='위험' for f in findings)}건, 주의 {sum(f['severity']=='주의' for f in findings)}건"}


def _scan_apks(pkgs: list[str]) -> list[dict]:
    """APK를 받아 ClamAV로 한 번에 검사 (백신 DB를 한 번만 읽는다)."""
    clam = shutil.which("clamscan") or "/opt/homebrew/bin/clamscan"
    s = _serial()
    out = {}
    with tempfile.TemporaryDirectory() as tmp:
        for p in pkgs:
            path = _sh(f"pm path {p}").splitlines()
            base = next((l[8:] for l in path if l.startswith("package:") and l.endswith("base.apk")), None)
            if base:
                _run(["-s", s, "pull", base, str(Path(tmp) / f"{p}.apk")], 120)
                if (Path(tmp) / f"{p}.apk").exists():
                    out[p] = None
        if out:
            r = subprocess.run([clam, "--no-summary", "-r", tmp], capture_output=True, text=True, timeout=900)
            for m in re.finditer(r"/([^/\n]+)\.apk: (.+) FOUND", r.stdout):
                out[m.group(1)] = m.group(2)
    return [{"package": p, "infected": v} for p, v in out.items()]


@mcp.tool()
def android_apps(query: str = "") -> list[dict] | str:
    """List apps the owner installed on their Android phone (package name + where it came from).
    query filters by package name substring (e.g. 'kakao', 'coupang')."""
    if not _serial():
        return _not_connected()
    q = query.lower().strip()
    return [{"package": p, "store": {"com.android.vending": "Play 스토어", "com.sec.android.app.samsungapps": "갤럭시 스토어"}.get(i, "기타/알 수 없음")}
            for p, i in sorted(_third_party().items()) if q in p.lower()][:80]


def _resolve(package: str) -> str | None:
    package = package.strip()
    pkgs = _sh("pm list packages").splitlines()
    names = [l[8:] for l in pkgs if l.startswith("package:")]
    if package in names:
        return package
    hits = [n for n in names if package.lower() in n.lower()]
    return hits[0] if len(hits) == 1 else None


@mcp.tool()
def android_app(action: str, package: str, permission: str = "") -> str:
    """Control an app on the owner's Android phone. Use the exact package name (find it with android_apps).
    action: 'open' | 'stop' (force stop) | 'disable' | 'enable' | 'uninstall' | 'revoke' (remove one permission,
    e.g. permission='android.permission.CAMERA') | 'info' (granted permissions, version).
    disable/uninstall/revoke ask the user to confirm first."""
    if not _serial():
        return _not_connected()
    pkg = _resolve(package)
    if not pkg:
        return f"'{package}' 앱을 찾지 못했어요. android_apps로 정확한 패키지 이름을 찾아 주세요."
    if action == "open":
        _sh(f"monkey -p {pkg} -c android.intent.category.LAUNCHER 1")
        return f"{pkg} 열었어요"
    if action == "stop":
        _sh(f"am force-stop {pkg}")
        return f"{pkg} 멈췄어요"
    if action == "enable":
        return _sh(f"pm enable {pkg}")
    if action == "info":
        dump = _sh(f"dumpsys package {pkg}")
        ver = (re.search(r"versionName=(\S+)", dump) or [None, "?"])[1]
        granted = sorted(set(re.findall(r"(android\.permission\.[A-Z_]+): granted=true", dump)))
        return json.dumps({"package": pkg, "version": ver, "granted": granted}, ensure_ascii=False)
    if action == "disable":
        return confirm.propose(f"휴대폰 앱 {pkg} 사용 중지 (다시 켤 수 있음)",
                               lambda: _sh(f"pm disable-user --user 0 {pkg}"))
    if action == "uninstall":
        return confirm.propose(f"휴대폰 앱 {pkg} 삭제 (앱 데이터도 지워짐)",
                               lambda: _sh(f"pm uninstall --user 0 {pkg}"))
    if action == "revoke":
        if not re.fullmatch(r"android\.permission\.[A-Z_]+", permission):
            return "permission은 android.permission.CAMERA 같은 형식이어야 해요."
        return confirm.propose(f"휴대폰 앱 {pkg}의 {permission} 권한 빼기",
                               lambda: _sh(f"pm revoke {pkg} {permission}") or "권한을 뺐어요")
    return "action은 open, stop, disable, enable, uninstall, revoke, info 중 하나예요."
