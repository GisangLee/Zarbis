"""컴퓨터 제어: 타이머/알람, 볼륨, 앱·웹 열기, 미디어 키, 시스템 상태. macOS·Windows(·Linux 일부) 공용."""

import itertools
import os
import platform
import shutil
import subprocess
import threading
import time
import webbrowser
from datetime import datetime, timedelta

import psutil

from .. import events, tts
from . import mcp

SYSTEM = platform.system()


# ── 타이머 / 알람 ───────────────────────────────────────────────
_timer_ids = itertools.count(1)
_timers: dict[int, dict] = {}


_stopwatch: dict = {"running": False, "started": 0.0, "elapsed": 0.0, "laps": []}


def timers_state() -> dict:
    """화면 타이머 패널용 상태 (화면이 남은 시간을 직접 센다)."""
    return {
        "timers": [{"id": i, "label": t["label"], "kind": t["kind"], "ends": t["at"].timestamp(),
                    "total": t["total"]} for i, t in sorted(_timers.items(), key=lambda x: x[1]["at"])],
        "stopwatch": {"running": _stopwatch["running"], "started": _stopwatch["started"],
                      "elapsed": _stopwatch["elapsed"], "laps": _stopwatch["laps"]},
    }


def _publish() -> None:
    events.emit("timers", **timers_state())


def _fire(timer_id: int) -> None:
    t = _timers.pop(timer_id, None)
    if not t:
        return
    _publish()
    msg = f"{t['label']} 시간이 됐어요." if t["label"] else "설정하신 시간이 됐어요."
    events.emit("timer", id=timer_id, label=t["label"], text=msg)
    for _ in range(2):  # 두 번 알려 준다
        tts.speak(msg, on_sentence=lambda i, s: events.emit("subtitle", index=i, text=s))
        time.sleep(1.5)
    events.emit("subtitle", index=-1, text="")


def _schedule(when: datetime, label: str, kind: str = "timer") -> str:
    timer_id = next(_timer_ids)
    delay = max(0.0, (when - datetime.now()).total_seconds())
    th = threading.Timer(delay, _fire, args=(timer_id,))
    th.daemon = True
    _timers[timer_id] = {"label": label, "at": when, "thread": th, "kind": kind, "total": delay}
    th.start()
    _publish()
    return f"Timer #{timer_id} set for {when:%H:%M:%S}" + (f" ({label})" if label else "") + "."


@mcp.tool()
def set_timer(minutes: float = 0, seconds: float = 0, label: str = "") -> str:
    """Start a countdown timer. JARVIS will say the label out loud when it ends. Example: 3-minute ramen timer."""
    total = minutes * 60 + seconds
    if total <= 0:
        return "Duration must be positive."
    return _schedule(datetime.now() + timedelta(seconds=total), label)


@mcp.tool()
def set_alarm(time_hhmm: str, label: str = "") -> str:
    """Set an alarm at a clock time today (or tomorrow if already passed), 24h format 'HH:MM'.
    Note: alarms are kept in memory only while JARVIS is running."""
    hh, mm = map(int, time_hhmm.split(":"))
    when = datetime.now().replace(hour=hh, minute=mm, second=0, microsecond=0)
    if when <= datetime.now():
        when += timedelta(days=1)
    return _schedule(when, label, kind="alarm")


@mcp.tool()
def list_timers() -> list[dict]:
    """List active timers and alarms with remaining time."""
    now = datetime.now()
    return [{"id": i, "label": t["label"], "at": f"{t['at']:%H:%M:%S}",
             "remaining_seconds": int((t["at"] - now).total_seconds())} for i, t in _timers.items()]


@mcp.tool()
def cancel_timer(timer_id: int) -> str:
    """Cancel a timer or alarm by id."""
    t = _timers.pop(timer_id, None)
    if not t:
        return "No such timer."
    t["thread"].cancel()
    _publish()
    return "Cancelled."


# ── 스톱워치 ────────────────────────────────────────────────────
def _sw_elapsed() -> float:
    return _stopwatch["elapsed"] + (time.time() - _stopwatch["started"] if _stopwatch["running"] else 0.0)


def _fmt(sec: float) -> str:
    m, s = divmod(sec, 60)
    h, m = divmod(int(m), 60)
    return (f"{h}시간 " if h else "") + (f"{m}분 " if m or h else "") + f"{s:.1f}초"


@mcp.tool()
def stopwatch(action: str) -> str:
    """Stopwatch shown on the JARVIS screen. action: start | stop (pause) | resume | lap | reset | status."""
    sw = _stopwatch
    if action in ("start", "resume"):
        if action == "start" and not sw["running"] and sw["elapsed"] == 0:
            sw["laps"] = []
        if not sw["running"]:
            sw.update(running=True, started=time.time())
        result = f"Stopwatch running ({_fmt(_sw_elapsed())})."
    elif action == "stop":
        if sw["running"]:
            sw.update(elapsed=_sw_elapsed(), running=False)
        result = f"Stopped at {_fmt(sw['elapsed'])}."
    elif action == "lap":
        if not sw["running"]:
            return "The stopwatch is not running."
        sw["laps"].append(round(_sw_elapsed(), 2))
        result = f"Lap {len(sw['laps'])}: {_fmt(sw['laps'][-1])}."
    elif action == "reset":
        sw.update(running=False, started=0.0, elapsed=0.0, laps=[])
        result = "Stopwatch reset."
    elif action == "status":
        return f"{'Running' if sw['running'] else 'Stopped'}: {_fmt(_sw_elapsed())}, laps: {len(sw['laps'])}."
    else:
        return "Unknown action. Use start, stop, resume, lap, reset or status."
    _publish()
    return result


# ── 볼륨 ────────────────────────────────────────────────────────
def _osascript(script: str) -> str:
    return subprocess.run(["osascript", "-e", script], capture_output=True, text=True).stdout.strip()


def _win_endpoint():
    from pycaw.pycaw import AudioUtilities
    speakers = AudioUtilities.GetSpeakers()
    if hasattr(speakers, "EndpointVolume"):  # pycaw >= 20240316
        return speakers.EndpointVolume
    from ctypes import POINTER, cast
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import IAudioEndpointVolume
    iface = speakers.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    return cast(iface, POINTER(IAudioEndpointVolume))


@mcp.tool()
def get_volume() -> str:
    """Get the current system output volume (0-100) and mute state."""
    if SYSTEM == "Darwin":
        return _osascript("get volume settings")
    if SYSTEM == "Windows":
        ep = _win_endpoint()
        return f"volume {round(ep.GetMasterVolumeLevelScalar() * 100)}, muted {bool(ep.GetMute())}"
    return subprocess.run(["amixer", "get", "Master"], capture_output=True, text=True).stdout


@mcp.tool()
def set_volume(level: int | None = None, mute: bool | None = None) -> str:
    """Set system output volume 0-100 and/or mute/unmute. For 'a bit louder', read get_volume first."""
    if level is not None:
        level = max(0, min(100, level))
    if SYSTEM == "Darwin":
        if level is not None:
            _osascript(f"set volume output volume {level}")
        if mute is not None:
            _osascript(f"set volume output muted {'true' if mute else 'false'}")
    elif SYSTEM == "Windows":
        ep = _win_endpoint()
        if level is not None:
            ep.SetMasterVolumeLevelScalar(level / 100, None)
        if mute is not None:
            ep.SetMute(int(mute), None)
    else:
        if level is not None:
            subprocess.run(["amixer", "set", "Master", f"{level}%"], check=False)
        if mute is not None:
            subprocess.run(["amixer", "set", "Master", "mute" if mute else "unmute"], check=False)
    return f"OK. Now: {get_volume()}"


# ── 앱 / 웹 ─────────────────────────────────────────────────────
@mcp.tool()
def open_app(name: str) -> str:
    """Open an application by name (e.g. 'Safari', 'Notes', 'Calculator', 'Spotify', 'chrome', 'notepad')."""
    if SYSTEM == "Darwin":
        r = subprocess.run(["open", "-a", name], capture_output=True, text=True)
    elif SYSTEM == "Windows":
        r = subprocess.run(["cmd", "/c", "start", "", name], capture_output=True, text=True)
    else:
        exe = shutil.which(name.lower())
        if not exe:
            return f"App '{name}' not found."
        subprocess.Popen([exe])
        return f"Opened {name}."
    return f"Opened {name}." if r.returncode == 0 else f"Could not open '{name}': {r.stderr.strip()}"


# 말로 부르는 폴더 이름 → 실제 경로
_FOLDER_ALIASES = {
    "다운로드": "~/Downloads", "downloads": "~/Downloads", "문서": "~/Documents", "documents": "~/Documents",
    "데스크톱": "~/Desktop", "바탕화면": "~/Desktop", "desktop": "~/Desktop", "사진": "~/Pictures",
    "pictures": "~/Pictures", "동영상": "~/Movies", "영화": "~/Movies", "음악": "~/Music", "홈": "~",
    "home": "~", "응용 프로그램": "/Applications", "애플리케이션": "/Applications", "applications": "/Applications",
    "라이브러리": "~/Library", "library": "~/Library", "휴지통": "~/.Trash", "trash": "~/.Trash",
    "icloud": "~/Library/Mobile Documents/com~apple~CloudDocs", "아이클라우드": "~/Library/Mobile Documents/com~apple~CloudDocs",
    "자비스": str(__import__("pathlib").Path(__file__).resolve().parents[3]),
}


def _find_folder(name: str) -> str | None:
    """이름으로 폴더 찾기 (macOS는 Spotlight, 그 외에는 홈 아래 얕게 탐색). 가장 최근에 쓴 것을 고른다."""
    from pathlib import Path

    home = Path.home()
    if SYSTEM == "Darwin":
        q = name.replace('"', "")
        r = subprocess.run(["mdfind", "-onlyin", str(home),
                            f'kMDItemContentType == "public.folder" && kMDItemFSName == "*{q}*"cd'],
                           capture_output=True, text=True, timeout=10)
        cands = [Path(p) for p in r.stdout.splitlines()
                 if "/Library/" not in p and "/node_modules/" not in p and "/." not in p]
    else:
        cands = []
        for root, dirs, _ in os.walk(home):
            depth = len(Path(root).relative_to(home).parts)
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("node_modules", "AppData", "Library")]
            cands += [Path(root) / d for d in dirs if name.lower() in d.lower()]
            if depth >= 4:
                dirs[:] = []
    if not cands:
        return None
    exact = [c for c in cands if c.name.lower() == name.lower()]
    pool = exact or cands
    pool.sort(key=lambda p: (len(p.parts), -p.stat().st_mtime if p.exists() else 0))
    return str(pool[0])


@mcp.tool()
def open_folder(path_or_name: str) -> str:
    """Open a folder (or reveal a file) in Finder / File Explorer, when the user asks to open or show a folder.
    Accepts a path ("~/Library", "/Applications"), a common name ("다운로드", "문서", "바탕화면", "라이브러리",
    "휴지통"), or a folder name to search for ("자비스 프로젝트", "회의자료"). Never use open_url for folders."""
    from pathlib import Path

    raw = path_or_name.strip().strip('"')
    key = raw.lower().removesuffix(" 폴더").strip()
    target = _FOLDER_ALIASES.get(key) or _FOLDER_ALIASES.get(key.replace(" ", "")) or raw
    p = Path(os.path.expanduser(target))
    if not p.exists():
        found = _find_folder(raw.removesuffix(" 폴더").strip())
        if not found:
            return f"Could not find a folder named '{raw}'. Ask the user for a more specific name or path."
        p = Path(found)
    if SYSTEM == "Darwin":
        cmd = ["open", str(p)] if p.is_dir() else ["open", "-R", str(p)]  # 파일이면 Finder에서 선택해 보여 줌
    elif SYSTEM == "Windows":
        cmd = ["explorer", str(p)] if p.is_dir() else ["explorer", "/select,", str(p)]
    else:
        cmd = ["xdg-open", str(p if p.is_dir() else p.parent)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if SYSTEM != "Windows" and r.returncode != 0:  # explorer는 성공해도 1을 돌려준다
        return f"Could not open {p}: {r.stderr.strip()[:200]}"
    return f"Opened {p} in {'Finder' if SYSTEM == 'Darwin' else 'the file manager'}."


@mcp.tool()
def open_url(url: str) -> str:
    """Open a web page in the default browser (e.g. a YouTube search URL).
    Do NOT use this for maps, places, directions or locations (Kakao/Naver/Google Maps): show those on the
    JARVIS screen with show_map / place_search / driving_time / weather, unless the user explicitly asks to
    open them in the browser."""
    if url.startswith(("/", "~", "file:")) or (len(url) > 2 and url[1] == ":" and url[2] in "\\/"):
        return open_folder(url.removeprefix("file://"))  # 파일 경로는 브라우저가 아니라 파일 관리자로
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    webbrowser.open(url)
    return f"Opened {url}."


# ── 미디어 키 ───────────────────────────────────────────────────
@mcp.tool()
def media_control(action: str) -> str:
    """Control whatever media is playing system-wide: 'play_pause', 'next', 'previous'.
    For Spotify-specific control prefer the spotify_* tools."""
    if SYSTEM == "Windows":
        import ctypes
        vk = {"play_pause": 0xB3, "next": 0xB0, "previous": 0xB1}.get(action)
        if vk is None:
            return "Unknown action."
        ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
        ctypes.windll.user32.keybd_event(vk, 0, 2, 0)
        return "OK."
    if SYSTEM == "Darwin":
        # macOS는 전역 미디어 키를 보내기 어렵다 → 실행 중인 Spotify / 음악 앱을 직접 제어
        cmd = {"play_pause": "playpause", "next": "next track", "previous": "previous track"}.get(action)
        if cmd is None:
            return "Unknown action."
        for app in ("Spotify", "Music"):
            if _osascript(f'application "{app}" is running') == "true":
                _osascript(f'tell application "{app}" to {cmd}')
                return f"OK ({app})."
        return "No music app is running."
    return "Not supported on this OS."


# ── 시스템 상태 ─────────────────────────────────────────────────
@mcp.tool()
def system_status() -> dict:
    """Battery, CPU, memory and disk usage of this computer."""
    battery = psutil.sensors_battery()
    disk = psutil.disk_usage("C:\\" if SYSTEM == "Windows" else "/")
    return {
        "battery_percent": round(battery.percent) if battery else None,
        "charging": battery.power_plugged if battery else None,
        "cpu_percent": psutil.cpu_percent(interval=0.5),
        "memory_percent": psutil.virtual_memory().percent,
        "disk_free_gb": round(disk.free / 1e9, 1),
    }
