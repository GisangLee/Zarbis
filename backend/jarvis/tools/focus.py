"""백그라운드 앱 조작 시 화면·포커스를 건드리지 않기.

자비스가 음악 앱 등을 켜거나 조작할 때 그 앱 창이 뜨거나 앞으로 전환되면 안 된다.
- launch_hidden(): 창을 띄우지 않고 실행 (macOS: open -g -j / Windows: 최소화 실행)
- keep_focus(): 작업 전 맨 앞 앱을 기억했다가, 대상 앱이 앞으로 나오면 숨기고 원래 앱으로 되돌림
"""

import os
import platform
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

SYSTEM = platform.system()


# ── macOS (JXA로 AppKit 직접 호출: 별도 권한 불필요) ─────────────
def _jxa(script: str) -> str:
    r = subprocess.run(["osascript", "-l", "JavaScript", "-e", "ObjC.import('AppKit');" + script],
                       capture_output=True, text=True)
    return r.stdout.strip()


def _mac_frontmost() -> str:
    return _jxa("$.NSWorkspace.sharedWorkspace.frontmostApplication.bundleIdentifier.js")


def _mac_hide_and_restore(bundle: str, previous: str) -> None:
    _jxa(f"""
    var a = $.NSRunningApplication.runningApplicationsWithBundleIdentifier('{bundle}');
    for (var i = 0; i < a.count; i++) a.objectAtIndex(i).hide;
    var p = $.NSRunningApplication.runningApplicationsWithBundleIdentifier('{previous}');
    if ('{previous}' && p.count > 0) p.firstObject.activateWithOptions($.NSApplicationActivateIgnoringOtherApps);
    """)


# ── Windows (user32) ────────────────────────────────────────────
def _win_foreground() -> int:
    import ctypes
    return ctypes.windll.user32.GetForegroundWindow()


def _win_process_name(hwnd: int) -> str:
    import ctypes
    from ctypes import wintypes
    pid = wintypes.DWORD()
    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid.value)  # QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    buf = ctypes.create_unicode_buffer(260)
    size = wintypes.DWORD(260)
    ctypes.windll.kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
    ctypes.windll.kernel32.CloseHandle(h)
    return Path(buf.value).name.lower()


def _win_minimize_and_restore(exe: str, previous: int) -> None:
    import ctypes
    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if hwnd and hwnd != previous and _win_process_name(hwnd) == exe.lower():
        user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE
        if previous:
            user32.SetForegroundWindow(previous)


# ── 공용 ────────────────────────────────────────────────────────
def launch_hidden(mac_app: str, win_exe_paths: list[Path] = (), win_uri: str = "") -> None:
    """창을 띄우지 않고 앱을 실행한다."""
    if SYSTEM == "Darwin":
        subprocess.run(["open", "-g", "-j", "-a", mac_app], check=False)
    elif SYSTEM == "Windows":
        exe = next((p for p in win_exe_paths if p.exists()), None)
        if exe:
            subprocess.Popen([str(exe), "--minimized"], creationflags=0x00000008)  # DETACHED_PROCESS
        elif win_uri:
            subprocess.run(["cmd", "/c", "start", "/min", "", win_uri], check=False)


# macOS 감시 스크립트: 한 프로세스로 계속 돌면서 20ms마다 확인 (매번 osascript를 띄우면 0.1~0.3초 늦음)
_MAC_GUARD = r"""
ObjC.import('AppKit');
function hideAll(bundle) {
  var a = $.NSRunningApplication.runningApplicationsWithBundleIdentifier(bundle);
  for (var i = 0; i < a.count; i++) a.objectAtIndex(i).hide;
}
function run(argv) {
  var target = argv[0], prev = argv[1];
  var ws = $.NSWorkspace.sharedWorkspace;
  var p = $.NSRunningApplication.runningApplicationsWithBundleIdentifier(prev);
  var prevApp = p.count > 0 ? p.firstObject : null;
  while (true) {  // 파이썬 쪽에서 종료시킬 때까지
    $.NSRunLoop.currentRunLoop.runUntilDate($.NSDate.dateWithTimeIntervalSinceNow(0.02));
    var f = ws.frontmostApplication;
    if (f && f.bundleIdentifier.js === target) {
      hideAll(target);
      if (prevApp) prevApp.activateWithOptions($.NSApplicationActivateIgnoringOtherApps);
    }
  }
}
"""


@contextmanager
def keep_focus(mac_bundle: str, win_exe: str, settle: float = 2.5):
    """with 블록 동안(+ 끝난 뒤 settle초) 대상 앱이 앞으로 나오는 즉시 숨기고 원래 앱으로 포커스를 되돌린다.
    앱이 켜지거나 곡을 바꿀 때 스스로 앞으로 나오는 경우까지 막는다."""
    if SYSTEM == "Darwin":
        before = _mac_frontmost()
        if before == mac_bundle:
            yield  # 사용자가 원래 그 앱을 보고 있었다면 건드리지 않는다
            return
        guard = subprocess.Popen(["osascript", "-l", "JavaScript", "-e", _MAC_GUARD, mac_bundle, before],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(0.15)  # 감시가 시작된 뒤에 작업하도록
        try:
            yield
        finally:
            time.sleep(settle)  # 늦게 튀어나오는 경우 대비
            guard.terminate()
            guard.wait()
            _mac_hide_and_restore(mac_bundle, "")  # 앞으로 안 나왔어도 창은 숨겨 둔다
        return

    if SYSTEM == "Windows":
        before = _win_foreground()
        done = threading.Event()

        def guard_win() -> None:
            while not done.wait(0.03):
                _win_minimize_and_restore(win_exe, before)

        watcher = threading.Thread(target=guard_win, name="keep-focus", daemon=True)
        watcher.start()
        try:
            yield
        finally:
            time.sleep(settle)
            done.set()
            watcher.join()
        return

    yield


WIN_SPOTIFY_PATHS = [Path(os.environ.get("APPDATA", "")) / "Spotify" / "Spotify.exe"]
