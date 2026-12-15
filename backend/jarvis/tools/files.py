"""사용자가 지목한 파일·폴더 삭제와 앱 완전 삭제.

원칙: 사용자가 직접 말한 것만, 경로와 크기를 읽어 주고 "응"을 받은 뒤 실행 (confirm.py).
- 기본은 휴지통으로 이동 (Finder의 '되돌려 놓기' 가능). 공간은 휴지통을 비워야 확보 → empty_trash.
- macOS 핵심 폴더, 홈/문서 같은 최상위 폴더 자체, 키체인·SSH 키, 자비스 자신은 어떤 경우에도 지우지 않는다.
- 관리자 소유 항목(예: /Library 아래 앱)은 macOS가 암호를 물어본다.
"""

import os
import platform
import plistlib
import shutil
import subprocess
from pathlib import Path

from . import confirm, mcp
from .disk import _gb, _rel, _size
from .system import _FOLDER_ALIASES, _find_folder

SYSTEM = platform.system()
HOME = Path.home()
JARVIS_DIR = Path(__file__).resolve().parents[3]

_PROTECTED_EXACT = {Path(p) for p in (
    "/", "/System", "/Library", "/Applications", "/Users", "/usr", "/bin", "/sbin", "/etc", "/var", "/private",
    "/opt", "/Volumes", "/cores", "/dev", "C:\\", "C:\\Windows", "C:\\Program Files", "C:\\Users")} | {
    HOME, HOME / "Library", HOME / "Documents", HOME / "Desktop", HOME / "Downloads", HOME / "Pictures",
    HOME / "Movies", HOME / "Music", HOME / "Applications", HOME / "Library/Application Support",
    HOME / "Library/Mobile Documents", HOME / "AppData"}
_PROTECTED_TREES = [Path("/System"), Path("/usr"), Path("/bin"), Path("/sbin"), Path("/private/etc"),
                    HOME / ".ssh", HOME / ".gnupg", HOME / "Library/Keychains", Path("/Library/Keychains"),
                    JARVIS_DIR, HOME / ".jarvis", Path("C:\\Windows")]


def _blocked(p: Path) -> str | None:
    try:
        r = p.resolve()
    except OSError:
        r = p
    if r in _PROTECTED_EXACT or p in _PROTECTED_EXACT:
        return "최상위·시스템 폴더 자체는 지울 수 없어요"
    for t in _PROTECTED_TREES:
        if r == t or t in r.parents:
            return "시스템 핵심 파일·보안 키·자비스 자신은 지울 수 없어요"
    return None


def _resolve(item: str) -> Path | None:
    raw = item.strip().strip('"')
    key = raw.lower().removesuffix(" 폴더").strip()
    target = _FOLDER_ALIASES.get(key) or raw
    p = Path(os.path.expanduser(target))
    if p.exists():
        return p
    found = _find_folder(raw.removesuffix(" 폴더").strip())
    return Path(found) if found else None


def _trash(p: Path) -> tuple[bool, str]:
    """휴지통으로 이동. macOS는 Finder(되돌려 놓기 지원, 권한이 필요하면 Finder가 암호를 물음)."""
    if SYSTEM == "Darwin":
        esc = str(p).replace("\\", "\\\\").replace('"', '\\"')
        r = subprocess.run(["osascript", "-e", f'tell application "Finder" to delete (POSIX file "{esc}" as alias)'],
                           capture_output=True, text=True, timeout=600)
        return r.returncode == 0, r.stderr.strip()[:200]
    try:
        from send2trash import send2trash  # type: ignore
        send2trash(str(p))
        return True, ""
    except ImportError:
        shutil.rmtree(p) if p.is_dir() else p.unlink()
        return True, "휴지통 기능이 없어 바로 삭제했어요"
    except OSError as e:
        return False, str(e)


def _propose_delete(paths: list[Path], title: str) -> str:
    items = [(p, _size(p)) for p in paths]
    total = sum(s for _, s in items)
    listing = ", ".join(f"{_rel(p)} ({_gb(s)}GB)" for p, s in items[:6])

    def run() -> str:
        done, failed = [], []
        for p, s in items:
            ok, err = _trash(p)
            (done if ok else failed).append((p, s, err))
        msg = f"Moved to Trash: {', '.join(_rel(p) for p, _, _ in done) or 'nothing'} (~{_gb(sum(s for _, s, _ in done))}GB)."
        if failed:
            msg += f" Failed: {', '.join(f'{_rel(p)} ({e})' for p, _, e in failed)}."
        if done:
            msg += " Space is freed when the Trash is emptied: offer empty_trash."
        return msg

    return confirm.propose(f"{title}: {listing}, 합계 약 {_gb(total)}GB를 휴지통으로 옮김", run)


@mcp.tool()
def delete_items(items: list[str]) -> str:
    """Delete files or folders the user explicitly asked to delete (e.g. "Application Support의 메이플스토리 지워").
    items: paths ("~/Library/Application Support/MapleStory") or folder names to search for.
    Moves them to the Trash after the user confirms (reversible until the Trash is emptied).
    Core system folders, top-level home folders themselves, keys and JARVIS itself are always refused.
    To remove an application completely, prefer uninstall_app."""
    paths, notes = [], []
    for it in items:
        p = _resolve(it)
        if not p:
            notes.append(f"'{it}' not found")
            continue
        why = _blocked(p)
        if why:
            notes.append(f"{_rel(p)}: {why}")
            continue
        paths.append(p)
    if not paths:
        return "Nothing to delete. " + "; ".join(notes)
    out = _propose_delete(paths, "삭제")
    return out + (f" Not included: {'; '.join(notes)}." if notes else "")


# ── 앱 완전 삭제 ────────────────────────────────────────────────
def _find_apps(name: str) -> list[Path]:
    if SYSTEM != "Darwin":
        return []
    q = name.replace('"', "").replace(" ", "")
    r = subprocess.run(["mdfind", f'kMDItemContentType == "com.apple.application-bundle" && '
                                  f'(kMDItemFSName == "*{q}*"cd || kMDItemDisplayName == "*{name}*"cd)'],
                       capture_output=True, text=True, timeout=10)
    apps = [Path(p) for p in r.stdout.splitlines()
            if p.endswith(".app") and "/System/" not in p and ".app/" not in p[:-4]]  # 다른 앱 안의 앱 제외
    return [a for a in apps if not _blocked(a)][:5]


def _bundle_id(app: Path) -> str:
    try:
        with open(app / "Contents/Info.plist", "rb") as f:
            return plistlib.load(f).get("CFBundleIdentifier", "")
    except (OSError, plistlib.InvalidFileException):
        return ""


def _leftovers(name: str, bundle: str) -> list[Path]:
    L = HOME / "Library"
    keys = {k.lower() for k in (name, name.replace(" ", ""), bundle) if k}
    out = []
    for base in ("Application Support", "Caches", "Logs", "Saved Application State", "HTTPStorages", "WebKit",
                 "Containers", "Group Containers", "Preferences", "Cookies"):
        d = L / base
        try:
            for e in os.scandir(d):
                n = e.name.lower()
                if any(k == n or n.startswith(k + ".") or (len(k) > 4 and k in n) for k in keys):
                    out.append(Path(e.path))
        except OSError:
            pass
    return [p for p in out if not _blocked(p)]


@mcp.tool()
def uninstall_app(name: str) -> str:
    """Completely remove an application the user asked to delete: the app bundle plus its leftover data
    (Application Support, caches, preferences, containers...). Quits it first. Asks the user to confirm.
    Example: "메이플스토리 지워" → uninstall_app("MapleStory")."""
    if SYSTEM != "Darwin":
        return "On Windows, use Settings → Apps → Installed apps to uninstall."
    apps = _find_apps(name)
    bundle = _bundle_id(apps[0]) if apps else ""
    left = _leftovers(apps[0].stem if apps else name, bundle) + (_leftovers(name, "") if apps else [])
    # 앱이 전용 폴더 안에 있으면(예: /Library/Application Support/Nexon/Maple/MapleStory.app) 그 폴더째
    def own_dir(a: Path) -> Path:
        par, n = a.parent, name.lower().replace(" ", "")
        pn = par.name.lower().replace(" ", "")
        if par.name not in ("Applications",) and len(pn) >= 4 and (pn in n or n in pn) and not _blocked(par):
            return par
        return a
    paths = list(dict.fromkeys([own_dir(a) for a in apps] + left))
    paths = [p for p in paths if not any(o != p and o in p.parents for o in paths)]
    if not paths:
        return f"Could not find an app or data named '{name}'."
    for a in apps:
        if bundle:
            subprocess.run(["osascript", "-e", f'tell application id "{bundle}" to quit'], capture_output=True, timeout=10)
    return _propose_delete(paths, f"{name} 앱 완전 삭제")


@mcp.tool()
def empty_trash() -> str:
    """Empty the Trash to actually free the space (after deleting things). Asks the user to confirm first;
    items in the Trash cannot be restored afterwards."""
    if SYSTEM != "Darwin":
        return "Not supported on this OS yet."
    import psutil

    def run() -> str:
        before = psutil.disk_usage("/System/Volumes/Data").free
        r = subprocess.run(["osascript", "-e", 'tell application "Finder" to empty trash'],
                           capture_output=True, text=True, timeout=900)
        after = psutil.disk_usage("/System/Volumes/Data").free
        if r.returncode != 0:
            return f"Could not empty the Trash: {r.stderr.strip()[:200]}"
        return f"Trash emptied. Freed ~{_gb(max(0, after - before))}GB. Free space now {_gb(after)}GB."

    return confirm.propose("휴지통 비우기 (비우면 되돌릴 수 없어요)", run)
