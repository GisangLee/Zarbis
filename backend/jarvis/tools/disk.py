"""디스크 용량 분석 + 정리.

disk_analyze: 사용자가 손댈 필요 없이 자비스가 직접 훑어서
  - 어디가 용량을 많이 쓰는지 (홈 폴더 / Library 안쪽 / 앱)
  - 지워도 되는 것 (캐시·휴지통·빌드 산출물: 지우면 자동으로 다시 생김)
  - 확인 후 정리할 것 (오래된 다운로드·설치 파일: 휴지통으로 이동이라 되돌릴 수 있음)
  - 직접 판단해야 하는 것 (아이폰 백업, Docker, 시뮬레이터, 큰 파일 등: 방법만 안내)
  을 분류해 돌려주고, 화면(DISK 스테이지)에 진행 상황과 결과를 그린다.
disk_cleanup: 위 결과의 id를 받아 대기 작업으로 만들고, 사용자가 다음 턴에 "응"이라고 해야 실행한다.
읽기는 자유, 지우기는 항상 확인. 개인 문서·사진은 절대 자동으로 지우지 않는다.
"""

import os
import platform
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psutil

from .. import events
from . import confirm, mcp

SYSTEM = platform.system()
HOME = Path.home()
CACHE_TTL = 600  # 10분 안에 다시 물으면 다시 훑지 않음
OLD_DAYS = 90

_last: dict = {}
_lock = threading.Lock()


def _emit(kind: str, **data) -> None:
    events.emit("disk", kind=kind, **data)


def _gb(n: int) -> float:
    return round(n / 1024**3, 1)


def _rel(p: Path | str) -> str:
    s = str(p)
    return "~" + s[len(str(HOME)):] if s.startswith(str(HOME)) else s


# ── 크기 재기 ───────────────────────────────────────────────────
def _du_tree(root: Path, depth: int) -> dict[str, int]:
    """root 아래 depth 단계까지 폴더별 크기(byte). macOS/Linux는 du 한 번, Windows는 직접 순회."""
    if SYSTEM != "Windows":
        try:
            r = subprocess.run(["du", "-k", "-d", str(depth), str(root)], capture_output=True, text=True,
                               timeout=240, errors="replace")
        except subprocess.TimeoutExpired:
            return {}
        out = {}
        for line in r.stdout.splitlines():
            size, _, path = line.partition("\t")
            if size.isdigit():
                out[path] = int(size) * 1024
        return out
    return _walk_tree(root, depth)


def _walk_tree(root: Path, depth: int, budget: float = 120) -> dict[str, int]:
    """Windows용: 폴더별 합계를 직접 계산 (시간 제한)."""
    t0 = time.time()
    sizes: dict[str, int] = {}
    base = len(root.parts)
    for dirpath, dirnames, filenames in os.walk(root, onerror=lambda e: None):
        if time.time() - t0 > budget:
            break
        total = 0
        for f in filenames:
            try:
                total += os.lstat(os.path.join(dirpath, f)).st_size
            except OSError:
                pass
        p = Path(dirpath)
        # 자기 자신과 depth 이내의 조상들에 더한다
        for i in range(len(p.parts), base - 1, -1):
            anc = Path(*p.parts[:i])
            if len(anc.parts) - base <= depth:
                sizes[str(anc)] = sizes.get(str(anc), 0) + total
    return sizes


def _size(p: Path) -> int:
    if not p.exists():
        return 0
    if p.is_file():
        return p.stat().st_size
    t = _du_tree(p, 0)
    return t.get(str(p), 0)


def _children(tree: dict[str, int], parent: Path, top: int = 8, min_bytes: int = 200 * 1024**2) -> list[dict]:
    pre = str(parent).rstrip("/") + os.sep
    kids = [(k, v) for k, v in tree.items() if k.startswith(pre) and os.sep not in k[len(pre):]]
    kids.sort(key=lambda kv: -kv[1])
    return [{"name": Path(k).name, "path": _rel(k), "gb": _gb(v)} for k, v in kids[:top] if v >= min_bytes]


# ── 정리 후보 정의 ──────────────────────────────────────────────
# safe: 지우면 앱이 필요할 때 다시 만든다 → 내용물 삭제
# review: 사용자 파일이지만 정리 대상일 가능성 큼 → 휴지통으로 이동 (되돌릴 수 있음)
# manual: 자동으로 지우면 위험 → 방법만 안내
def _candidates_spec() -> list[dict]:
    if SYSTEM == "Windows":
        local = Path(os.environ.get("LOCALAPPDATA", HOME / "AppData/Local"))
        return [
            {"id": "temp", "label": "임시 파일", "path": local / "Temp", "level": "safe"},
            {"id": "npm", "label": "npm 캐시", "path": local / "npm-cache", "level": "safe"},
            {"id": "pip", "label": "pip 캐시", "path": local / "pip/Cache", "level": "safe"},
            {"id": "uv", "label": "uv 캐시", "path": local / "uv/cache", "level": "safe"},
            {"id": "crash", "label": "오류 보고서", "path": local / "CrashDumps", "level": "safe"},
        ]
    L = HOME / "Library"
    spec = [
        {"id": "trash", "label": "휴지통", "path": HOME / ".Trash", "level": "safe"},
        {"id": "caches", "label": "앱 캐시", "path": L / "Caches", "level": "safe",
         "note": "앱이 필요하면 다시 만듭니다. 정리 직후 앱이 처음 한 번 조금 느릴 수 있어요."},
        {"id": "logs", "label": "로그 파일", "path": L / "Logs", "level": "safe"},
        {"id": "xcode_derived", "label": "Xcode 빌드 캐시", "path": L / "Developer/Xcode/DerivedData", "level": "safe"},
        {"id": "npm", "label": "npm 캐시", "path": HOME / ".npm/_cacache", "level": "safe"},
        {"id": "bun", "label": "bun 캐시", "path": HOME / ".bun/install/cache", "level": "safe"},
        {"id": "uv", "label": "uv 캐시", "path": HOME / ".cache/uv", "level": "safe"},
        {"id": "pip", "label": "pip 캐시", "path": HOME / ".cache/pip", "level": "safe"},
        {"id": "gradle", "label": "Gradle 캐시", "path": HOME / ".gradle/caches", "level": "safe"},
        {"id": "cargo", "label": "Rust 패키지 캐시", "path": HOME / ".cargo/registry/cache", "level": "safe"},
        {"id": "go", "label": "Go 빌드 캐시", "path": L / "Caches/go-build", "level": "safe", "dup_of": "caches"},
        {"id": "ios_support", "label": "iOS 기기 지원 파일", "path": L / "Developer/Xcode/iOS DeviceSupport", "level": "safe",
         "note": "아이폰을 Xcode에 다시 연결하면 다시 받습니다."},
        {"id": "simulators", "label": "iOS 시뮬레이터", "path": L / "Developer/CoreSimulator/Devices", "level": "manual",
         "how": "터미널에서 xcrun simctl delete unavailable 로 안 쓰는 것만 지우세요."},
        {"id": "xcode_archives", "label": "Xcode 아카이브", "path": L / "Developer/Xcode/Archives", "level": "manual",
         "how": "앱 출시 기록입니다. Xcode의 Organizer에서 오래된 것만 지우세요."},
        {"id": "android", "label": "Android SDK·에뮬레이터", "path": L / "Android/sdk", "level": "manual",
         "how": "Android Studio의 SDK Manager와 Device Manager에서 안 쓰는 시스템 이미지와 에뮬레이터를 지우세요."},
        {"id": "android_avd", "label": "Android 에뮬레이터 데이터", "path": HOME / ".android/avd", "level": "manual",
         "how": "Android Studio의 Device Manager에서 안 쓰는 에뮬레이터를 지우세요."},
        {"id": "ios_backup", "label": "아이폰 백업", "path": L / "Application Support/MobileSync/Backup", "level": "manual",
         "how": "Finder에서 아이폰을 선택하고 백업 관리에서 오래된 백업만 지우세요."},
        {"id": "docker", "label": "Docker 데이터", "path": L / "Containers/com.docker.docker", "level": "manual",
         "how": "자비스에게 '도커 정리해줘'라고 하면 빌드 캐시·안 쓰는 이미지를 정리합니다 (docker_cleanup)."},
        {"id": "steam", "label": "Steam 게임", "path": L / "Application Support/Steam/steamapps", "level": "manual",
         "how": "안 하는 게임은 자비스에게 지워 달라고 하세요 (delete_items / uninstall_app)."},
        {"id": "vagrant", "label": "Vagrant 가상머신 이미지", "path": HOME / ".vagrant.d/boxes", "level": "manual",
         "how": "터미널에서 vagrant box prune 으로 오래된 버전을 지우거나, 안 쓰면 vagrant box remove 로 지우세요."},
        {"id": "pnpm", "label": "pnpm 패키지 저장소", "path": L / "pnpm/store", "level": "manual",
         "how": "터미널에서 pnpm store prune 을 실행하면 어떤 프로젝트도 안 쓰는 패키지만 지웁니다."},
        {"id": "vscode_ext", "label": "VS Code 확장 프로그램", "path": HOME / ".vscode/extensions", "level": "manual",
         "how": "VS Code 확장 탭에서 안 쓰는 확장을 제거하세요. 예전 버전 폴더가 쌓여 있을 수 있어요."},
        {"id": "hf", "label": "AI 모델 캐시 (Hugging Face)", "path": HOME / ".cache/huggingface", "level": "manual",
         "how": "자비스 음성 인식 모델도 여기 있어서 통째로 지우면 다시 받아야 합니다. 안 쓰는 모델만 지우세요."},
    ]
    return spec


def _downloads_scan() -> tuple[dict, dict]:
    """다운로드 폴더: 설치 파일(.dmg 등)과 90일 넘게 안 건드린 파일."""
    d = HOME / "Downloads"
    inst_ext = {".dmg", ".pkg", ".iso", ".msi", ".exe", ".xip"}
    cutoff = time.time() - OLD_DAYS * 86400
    inst, old = [], []
    try:
        entries = list(os.scandir(d))
    except OSError:
        entries = []
    for e in entries:
        try:
            st = e.stat(follow_symlinks=False)
            size = st.st_size if e.is_file(follow_symlinks=False) else _size(Path(e.path))
        except OSError:
            continue
        if Path(e.name).suffix.lower() in inst_ext:
            inst.append((e.path, size))
        elif st.st_mtime < cutoff:
            old.append((e.path, size))
    mk = lambda id_, label, items, note: {  # noqa: E731
        "id": id_, "label": label, "level": "review", "bytes": sum(s for _, s in items),
        "files": [p for p, _ in items], "count": len(items), "path": _rel(d), "note": note}
    return (mk("installers", "다운로드의 설치 파일", inst, "설치가 끝난 .dmg/.pkg 등은 보통 필요 없습니다."),
            mk("downloads_old", f"다운로드의 {OLD_DAYS}일 넘은 파일", old, "휴지통으로 옮기니 필요하면 되돌릴 수 있어요."))


def _large_files(limit: int = 10) -> list[dict]:
    """1GB 넘는 파일 (macOS는 Spotlight라 즉시)."""
    if SYSTEM != "Darwin":
        return []
    try:
        r = subprocess.run(["mdfind", "-onlyin", str(HOME), "kMDItemFSSize > 1073741824"],
                           capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired:
        return []
    out = []
    for line in r.stdout.splitlines():
        p = Path(line)
        try:
            if p.is_file() and not p.is_symlink():
                out.append((p, p.stat().st_size))
        except OSError:
            pass
    out.sort(key=lambda x: -x[1])
    return [{"name": p.name, "path": _rel(p.parent), "gb": _gb(s)} for p, s in out[:limit]]


def _node_modules(trees: dict[str, int]) -> dict:
    """프로젝트의 node_modules (bun/npm install로 다시 만들 수 있음)."""
    found = [(k, v) for k, v in trees.items() if k.endswith(os.sep + "node_modules")
             and os.sep + "node_modules" + os.sep not in k and os.sep + "Library" + os.sep not in k]
    found.sort(key=lambda kv: -kv[1])
    return {"id": "node_modules", "label": "프로젝트 node_modules", "level": "manual",
            "bytes": sum(v for _, v in found), "count": len(found), "path": "프로젝트 폴더들",
            "how": "안 하는 프로젝트의 node_modules는 지워도 bun install로 다시 만들 수 있어요.",
            "top": [{"path": _rel(k), "gb": _gb(v)} for k, v in found[:5]]}


# ── 분석 ────────────────────────────────────────────────────────
@mcp.tool()
def disk_analyze(refresh: bool = False) -> dict:
    """Analyze this computer's disk usage by itself (takes ~1 minute; say "잠시만요" first) and show it on the
    JARVIS screen: biggest folders, what is safe to delete (caches, trash: regenerated automatically),
    what to review (old downloads, installers), and big items that need the user's judgment (iPhone backups,
    Docker, simulators, games, large files). Summarize the top findings and total reclaimable space in speech.
    Never tell the user to check storage settings manually; this tool does the analysis.
    Items needing judgment can still be removed when the user asks: uninstall_app, delete_items, docker_cleanup."""
    with _lock:
        if not refresh and _last and time.time() - _last["ts"] < CACHE_TTL:
            _emit("result", **_last["screen"])
            return _last["result"]

        root = Path("C:\\") if SYSTEM == "Windows" else Path("/")
        vol = "/System/Volumes/Data" if SYSTEM == "Darwin" and Path("/System/Volumes/Data").exists() else str(root)
        du = psutil.disk_usage(vol)
        total, free = du.total, du.free
        _emit("start", total=_gb(total), used=_gb(total - free), free=_gb(free))
        _emit("step", label="디스크 볼륨 확인")

        # 1) 홈 폴더 최상위 항목을 병렬로 훑는다 (Library는 3단계까지)
        tops = [Path(e.path) for e in os.scandir(HOME) if e.is_dir(follow_symlinks=False)]
        _emit("step", label=f"홈 폴더 {len(tops)}개 영역 병렬 스캔")
        trees: dict[str, int] = {}
        t0 = time.time()

        def scan(p: Path):
            depth = 4 if p.name == "Library" else 3
            return _du_tree(p, depth)

        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = {ex.submit(scan, p): p for p in tops}
            apps_fut = ex.submit(_du_tree, Path("/Applications"), 1) if SYSTEM == "Darwin" else None
            for f, p in futs.items():
                trees.update(f.result())
                if p.name in ("Library", "Documents", "Desktop", "Downloads", "Pictures", "Movies"):
                    _emit("step", label=f"{p.name} 스캔 완료 · {_gb(trees.get(str(p), 0))}GB")
            apps = apps_fut.result() if apps_fut else {}

        home_total = sum(trees.get(str(p), 0) for p in tops)
        top_folders = sorted(({"name": p.name, "path": _rel(p), "gb": _gb(trees.get(str(p), 0))} for p in tops),
                             key=lambda x: -x["gb"])[:8]
        if apps:
            top_folders.append({"name": "Applications (앱)", "path": "/Applications", "gb": _gb(apps.get("/Applications", 0))})
            top_folders.sort(key=lambda x: -x["gb"])
        lib = HOME / "Library"
        breakdown = {
            "Library": _children(trees, lib),
            "Application Support": _children(trees, lib / "Application Support", top=6),
            "Containers": _children(trees, lib / "Containers", top=5),
        }
        big_apps = _children(apps, Path("/Applications"), top=6, min_bytes=1024**3) if apps else []

        # 2) 정리 후보
        _emit("step", label="캐시·빌드 산출물·백업 분류")
        cands = []
        for c in _candidates_spec():
            p: Path = c["path"]
            b = trees.get(str(p))
            if b is None:
                b = _size(p) if p.exists() else 0
            if b < 100 * 1024**2:  # 100MB 미만은 생략
                continue
            item = {k: v for k, v in c.items() if k != "path"}
            item.update(bytes=b, path=_rel(p))
            cands.append(item)
        # Application Support 안의 5GB 넘는 앱 데이터(게임 등)는 이름을 붙여 판단 대상으로
        if SYSTEM == "Darwin":
            known = {c["path"] for c in cands}
            asup = lib / "Application Support"
            for k in _children(trees, asup, top=10, min_bytes=5 * 1024**3):
                if not any(kp.startswith(k["path"]) or k["path"].startswith(kp) for kp in known):
                    cands.append({"id": "app_" + k["name"].lower().replace(" ", "_")[:24], "label": f"{k['name']} 앱 데이터",
                                  "level": "manual", "bytes": int(k["gb"] * 1024**3), "path": k["path"],
                                  "how": f"{k['name']}을(를) 안 쓰면 자비스에게 '{k['name']} 지워줘'라고 하세요 (uninstall_app)."})
        cands += [x for x in _downloads_scan() if x["bytes"] >= 100 * 1024**2]
        nm = _node_modules(trees)
        if nm["bytes"] >= 300 * 1024**2:
            cands.append(nm)
        _emit("step", label="1GB 넘는 파일 검색")
        large = _large_files()

        order = {"safe": 0, "review": 1, "manual": 2}
        cands.sort(key=lambda c: (order[c["level"]], -c["bytes"]))
        safe_b = sum(c["bytes"] for c in cands if c["level"] == "safe" and not c.get("dup_of"))
        review_b = sum(c["bytes"] for c in cands if c["level"] == "review")
        for c in cands:
            c["gb"] = _gb(c["bytes"])

        screen = {
            "total": _gb(total), "used": _gb(total - free), "free": _gb(free), "home": _gb(home_total),
            "folders": top_folders, "breakdown": breakdown, "apps": big_apps,
            "candidates": [{k: c.get(k) for k in ("id", "label", "level", "gb", "path", "count")} for c in cands],
            "large": large, "safe_gb": _gb(safe_b), "review_gb": _gb(review_b), "seconds": round(time.time() - t0),
        }
        _emit("result", **screen)
        result = {
            "disk": {"total_gb": _gb(total), "used_gb": _gb(total - free), "free_gb": _gb(free),
                     "free_percent": round(free / total * 100)},
            "biggest_folders": top_folders[:6],
            "inside_library": breakdown["Library"][:5],
            "inside_application_support": breakdown["Application Support"][:4],
            "big_apps": big_apps[:4],
            "safe_to_delete": [{k: c.get(k) for k in ("id", "label", "gb", "note")} for c in cands if c["level"] == "safe"],
            "review_then_move_to_trash": [{k: c.get(k) for k in ("id", "label", "gb", "count", "note")} for c in cands if c["level"] == "review"],
            "needs_user_judgment": [{k: c.get(k) for k in ("id", "label", "gb", "how")} for c in cands if c["level"] == "manual"],
            "large_files": large[:5],
            "reclaimable_safe_gb": _gb(safe_b), "reclaimable_review_gb": _gb(review_b),
            "how_to_clean": "disk_cleanup(ids) with ids from safe_to_delete / review_then_move_to_trash; "
                            "it asks the user for confirmation first.",
        }
        _last.update(ts=time.time(), result=result, screen=screen, cands={c["id"]: c for c in cands})
        return result


# ── 정리 ────────────────────────────────────────────────────────
def _empty_dir(p: Path) -> int:
    """폴더 안의 내용만 지운다 (폴더 자체는 남김). 지운 바이트 수를 돌려준다."""
    freed = 0
    if not p.exists():
        return 0
    for e in list(os.scandir(p)):
        try:
            s = _size(Path(e.path))
            if e.is_dir(follow_symlinks=False):
                shutil.rmtree(e.path, ignore_errors=True)
            else:
                os.remove(e.path)
            freed += s if not os.path.exists(e.path) else 0
        except OSError:
            pass  # 사용 중이거나 권한 없는 파일은 건너뜀
    return freed


def _to_trash(paths: list[str]) -> int:
    freed = 0
    if SYSTEM == "Darwin":
        # Finder로 휴지통에 넣어야 '되돌려 놓기'가 된다. Finder 창은 열리지 않는다.
        for p in paths:
            if not os.path.exists(p):
                continue
            s = _size(Path(p))
            esc = p.replace("\\", "\\\\").replace('"', '\\"')
            r = subprocess.run(["osascript", "-e", f'tell application "Finder" to delete (POSIX file "{esc}" as alias)'],
                               capture_output=True, text=True, timeout=30)
            if r.returncode == 0:
                freed += s
        return freed
    try:  # Windows: 휴지통으로 (send2trash 없으면 건너뜀)
        from send2trash import send2trash  # type: ignore
    except ImportError:
        return 0
    for p in paths:
        try:
            s = _size(Path(p))
            send2trash(p)
            freed += s
        except OSError:
            pass
    return freed


@mcp.tool()
def disk_cleanup(ids: list[str]) -> str:
    """Clean up items found by disk_analyze. ids: from its safe_to_delete (contents deleted; regenerated
    automatically) or review_then_move_to_trash (moved to Trash, reversible). Items needing the user's
    judgment are never deleted automatically. Returns PENDING: ask the user to confirm first."""
    if not _last or time.time() - _last["ts"] > CACHE_TTL * 3:
        return "Run disk_analyze first."
    picked = [_last["cands"][i] for i in ids if i in _last["cands"] and _last["cands"][i]["level"] in ("safe", "review")]
    skipped = [i for i in ids if i not in {c["id"] for c in picked}]
    if not picked:
        return f"Nothing to clean among {ids}. Only safe/review items can be cleaned automatically."
    total = _gb(sum(c["bytes"] for c in picked if not c.get("dup_of")))
    summary = ", ".join(f"{c['label']} {c['gb']}GB" for c in picked)
    trash_note = " (다운로드 파일은 휴지통으로 이동)" if any(c["level"] == "review" for c in picked) else ""
    _emit("pending", label=f"정리 승인 대기 · {summary} · 약 {total}GB{trash_note}")

    def run() -> str:
        freed = 0
        spec = {c["id"]: c["path"] for c in _candidates_spec()}
        for c in picked:
            _emit("step", label=f"정리 중 · {c['label']}")
            if c["id"] == "trash" and SYSTEM == "Darwin":
                subprocess.run(["osascript", "-e", 'tell application "Finder" to empty trash'], capture_output=True, timeout=120)
                freed += c["bytes"]
            elif c["level"] == "safe":
                freed += _empty_dir(spec[c["id"]])
            else:
                # 휴지통으로 옮기면 공간은 휴지통을 비울 때 확보된다
                _to_trash(c.get("files", []))
        _last.clear()  # 다음 분석은 새로 훑기
        free = psutil.disk_usage("/System/Volumes/Data" if SYSTEM == "Darwin" else "C:\\" if SYSTEM == "Windows" else "/").free
        _emit("cleaned", freed=_gb(freed), free=_gb(free))
        moved = [c["label"] for c in picked if c["level"] == "review"]
        msg = f"Cleaned. Freed about {_gb(freed)}GB. Free space now {_gb(free)}GB."
        if moved:
            msg += f" Moved to Trash (space is freed when the Trash is emptied): {', '.join(moved)}."
        return msg

    note = f" Skipped (not auto-cleanable): {skipped}." if skipped else ""
    return confirm.propose(f"디스크 정리: {summary}, 합계 약 {total}GB{trash_note}", run) + note
