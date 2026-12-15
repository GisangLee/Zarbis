"""Spotify.

두 가지 방식:
1. Web API (Premium 계정): 검색·재생·기기 제어 모두 가능. .env에 SPOTIFY_CLIENT_ID/SECRET + 로그인 필요.
2. 데스크톱 앱 직접 조작 (무료 계정 가능): Premium이 없거나 API가 막히면 자동으로 이 방식.
   - macOS: AppleScript로 재생/일시정지/다음 곡/지금 재생 중/특정 곡 재생
   - Windows: 미디어 키 + spotify: 링크 열기 + 창 제목으로 지금 재생 중 확인
   곡 검색 API가 없으므로, 모델이 웹 검색으로 open.spotify.com 링크를 찾아 spotify_play에 넘긴다.
"""

import csv
import io
import logging
import platform
import re
import subprocess
import time

import spotipy
from spotipy.cache_handler import CacheFileHandler
from spotipy.oauth2 import SpotifyOAuth

from ..config import SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET, SPOTIFY_REDIRECT_URI, SPOTIFY_TOKEN
from . import mcp
from .focus import WIN_SPOTIFY_PATHS, keep_focus, launch_hidden

log = logging.getLogger("jarvis.spotify")
SYSTEM = platform.system()

SCOPE = "user-read-playback-state user-modify-playback-state user-read-currently-playing"
MAC_BUNDLE = "com.spotify.client"
WIN_EXE = "Spotify.exe"
SPOTIFY_LINK = re.compile(
    r"(?:open\.spotify\.com/(?:intl-[a-z-]+/)?|spotify:)(track|album|playlist|artist|episode|show)[/:]([A-Za-z0-9]+)"
)

_client: spotipy.Spotify | None = None
_api_blocked = False  # Premium이 없어 403을 받으면 이후로는 데스크톱 앱 방식만 쓴다


# ── Web API (Premium) ───────────────────────────────────────────
def _auth(open_browser: bool = False) -> SpotifyOAuth:
    return SpotifyOAuth(
        client_id=SPOTIFY_CLIENT_ID, client_secret=SPOTIFY_CLIENT_SECRET, redirect_uri=SPOTIFY_REDIRECT_URI,
        scope=SCOPE, cache_handler=CacheFileHandler(cache_path=str(SPOTIFY_TOKEN)), open_browser=open_browser,
    )


def is_configured() -> bool:
    return bool(SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET)


def is_connected() -> bool:
    if not is_configured():
        return False
    auth = _auth()
    return auth.validate_token(auth.get_cached_token()) is not None


def login() -> bool:
    """브라우저로 Spotify 로그인 (setup에서 호출). Premium이 없으면 로그인만 되고 API는 막힌다."""
    if not is_configured():
        return False
    spotipy.Spotify(auth_manager=_auth(open_browser=True)).current_user()
    return True


def _api() -> spotipy.Spotify | None:
    global _client
    if _api_blocked or not is_connected():
        return None
    if _client is None:
        _client = spotipy.Spotify(auth_manager=_auth(), requests_timeout=10, retries=0)
    return _client


def _try_api(fn):
    """API로 시도하고, 쓸 수 없으면 None을 돌려 데스크톱 앱 방식으로 넘어가게 한다."""
    global _api_blocked
    sp = _api()
    if sp is None:
        return None
    try:
        return fn(sp)
    except spotipy.SpotifyException as e:
        if e.http_status == 403:
            log.info("Spotify Web API blocked (no Premium) → using desktop app control")
            _api_blocked = True
            return None
        return f"Spotify error: {e.msg}"


def _api_device(sp: spotipy.Spotify) -> str | None:
    for attempt in range(8):
        devices = sp.devices().get("devices", [])
        if devices:
            return next((d for d in devices if d["is_active"]), devices[0])["id"]
        if attempt == 0:
            _launch_app()
        time.sleep(1.5)
    return None


# ── 데스크톱 앱 (무료 계정 가능) ────────────────────────────────
def _osascript(script: str) -> tuple[bool, str]:
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    return r.returncode == 0, (r.stdout or r.stderr).strip()


def _app_installed() -> bool:
    if SYSTEM == "Darwin":
        return subprocess.run(["open", "-Ra", "Spotify"], capture_output=True).returncode == 0
    return True  # Windows는 설치 여부를 확실히 알기 어려워 일단 시도


def _app_running() -> bool:
    if SYSTEM == "Darwin":
        return _osascript('application "Spotify" is running')[1] == "true"
    if SYSTEM == "Windows":
        out = subprocess.run(["tasklist", "/fi", "imagename eq Spotify.exe"], capture_output=True, text=True).stdout
        return "Spotify.exe" in out
    return False


def _launch_app() -> None:
    """창을 띄우지 않고 Spotify를 실행한다 (자비스는 앱 화면·앱 전환 없이 뒤에서만 조작)."""
    launch_hidden("Spotify", WIN_SPOTIFY_PATHS, win_uri="spotify:")
    for _ in range(20):  # 최대 10초 대기
        if _app_running():
            time.sleep(1.5)  # 창이 뜬 뒤 재생 준비까지 조금 더
            return
        time.sleep(0.5)


def _ensure_app() -> str | None:
    if not _app_installed():
        return "The Spotify desktop app is not installed on this computer. Tell the user to install it."
    if not _app_running():
        _launch_app()
    return None


def _background(launching: bool):
    """Spotify 창이 앞으로 나오면 숨기고 원래 앱으로 되돌린다. 새로 켤 때는 더 오래 지켜본다."""
    return keep_focus(MAC_BUNDLE, WIN_EXE, settle=3.0 if launching else 0.6)


def _media_key(action: str) -> None:
    import ctypes
    vk = {"play_pause": 0xB3, "next": 0xB0, "previous": 0xB1}[action]
    ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
    ctypes.windll.user32.keybd_event(vk, 0, 2, 0)


def _windows_now_playing() -> str:
    """Spotify 창 제목이 '아티스트 - 곡명'이다 (일시정지 중이면 'Spotify')."""
    out = subprocess.run(["tasklist", "/v", "/fo", "csv", "/fi", "imagename eq Spotify.exe"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    for row in csv.reader(io.StringIO(out)):
        title = row[-1] if row else ""
        if " - " in title:
            return title
    return ""


def _local_play(uri: str) -> str:
    with _background(launching=not _app_running()):
        err = _ensure_app()
        if err:
            return err
        if SYSTEM == "Darwin":
            # 막 켜진 직후엔 명령이 무시되고 이전 곡이 이어 나올 수 있어, 원하는 곡인지 확인하며 재시도
            if not uri.startswith("spotify:track:"):  # 앨범/플레이리스트/아티스트는 재생 명령으로
                ok, out = _osascript(f'tell application "Spotify" to play track "{uri}"')
                return "Playing." if ok else f"Spotify app error: {out}"
            for attempt in range(4):
                if attempt == 0:  # 곡 링크를 백그라운드로 열면 대개 그 곡이 재생된다
                    subprocess.run(["open", "-g", uri], check=False)
                else:  # 안 바뀌었으면 재생 명령으로 (Spotify가 앞으로 나오려 하지만 keep_focus가 되돌림)
                    _osascript(f'tell application "Spotify" to play track "{uri}"')
                time.sleep(1.0)
                if _osascript('tell application "Spotify" to return id of current track')[1] == uri:
                    return "Playing."
            return "Sent play command, but Spotify may still be loading. Ask the user if it's playing."
        if SYSTEM == "Windows":
            subprocess.run(["cmd", "/c", "start", "/min", "", uri], check=False)
            return "Opened it in the Spotify app (the user may need to press play)."
    return "Not supported on this OS."


# ── 도구 ────────────────────────────────────────────────────────
@mcp.tool()
def spotify_play(query: str = "", kind: str = "track") -> str:
    """Play music on Spotify. query = an open.spotify.com link / spotify: URI, or a song/artist/playlist name
    (kind = 'track' | 'artist' | 'album' | 'playlist'). Empty query resumes playback.
    If it answers that search is unavailable, use web search to find the open.spotify.com link
    (e.g. search 'open.spotify.com track 아이유 좋은 날') and call this again with that link."""
    link = SPOTIFY_LINK.search(query)
    uri = f"spotify:{link.group(1)}:{link.group(2)}" if link else ""

    def api(sp: spotipy.Spotify) -> str:
        device = _api_device(sp)
        if not device:
            return "No Spotify device found. Ask the user to open Spotify."
        if not query:
            sp.start_playback(device_id=device)
            return "Resumed."
        if uri:
            target = uri
        else:
            k = kind if kind in ("track", "artist", "album", "playlist") else "track"
            items = [i for i in sp.search(q=query, type=k, limit=1, market="from_token")[f"{k}s"]["items"] if i]
            if not items:
                return f"Nothing found on Spotify for '{query}'."
            target = items[0]["uri"]
        if target.startswith("spotify:track:"):
            sp.start_playback(device_id=device, uris=[target])
        else:
            sp.start_playback(device_id=device, context_uri=target)
        return "Playing."

    result = _try_api(api)
    if result is not None:
        return result
    if not query:
        return spotify_control("resume")
    if not uri:
        return ("Spotify search is unavailable (no Premium). Use web search to find the open.spotify.com "
                f"link for '{query}', then call spotify_play with that link.")
    return _local_play(uri)


@mcp.tool()
def spotify_control(action: str) -> str:
    """Control Spotify playback: 'pause', 'resume', 'next', 'previous', 'shuffle_on', 'shuffle_off'."""
    def api(sp: spotipy.Spotify) -> str:
        fns = {"pause": sp.pause_playback, "resume": sp.start_playback, "next": sp.next_track,
               "previous": sp.previous_track, "shuffle_on": lambda: sp.shuffle(True),
               "shuffle_off": lambda: sp.shuffle(False)}
        if action not in fns:
            return "Unknown action."
        fns[action]()
        return "OK."

    result = _try_api(api)
    if result is not None:
        return result
    with _background(launching=not _app_running()):
        return _local_control(action)


def _local_control(action: str) -> str:
    err = _ensure_app()
    if err:
        return err
    if SYSTEM == "Darwin":
        cmd = {"pause": "pause", "resume": "play", "next": "next track", "previous": "previous track",
               "shuffle_on": "set shuffling to true", "shuffle_off": "set shuffling to false"}.get(action)
        if not cmd:
            return "Unknown action."
        ok, out = _osascript(f'tell application "Spotify" to {cmd}')
        return "OK." if ok else f"Spotify app error: {out}"
    if SYSTEM == "Windows":
        playing = bool(_windows_now_playing())
        if action == "next" or action == "previous":
            _media_key(action)
        elif (action == "pause" and playing) or (action == "resume" and not playing):
            _media_key("play_pause")
        elif action.startswith("shuffle"):
            return "Shuffle can't be changed without Spotify Premium on Windows."
        return "OK."
    return "Not supported on this OS."


@mcp.tool()
def spotify_volume(level: int) -> str:
    """Set Spotify's own volume 0-100 (separate from the system volume)."""
    level = max(0, min(100, level))
    result = _try_api(lambda sp: (sp.volume(level), "OK.")[1])
    if result is not None:
        return result
    if SYSTEM == "Darwin" and _app_running():
        with _background(launching=False):
            ok, out = _osascript(f'tell application "Spotify" to set sound volume to {level}')
        return "OK." if ok else out
    return "Use set_volume (system volume) instead."


@mcp.tool()
def spotify_now_playing() -> dict | str:
    """What is playing on Spotify right now."""
    def api(sp: spotipy.Spotify):
        cur = sp.current_playback()
        if not cur or not cur.get("item"):
            return "Nothing is playing."
        item = cur["item"]
        return {"title": item["name"], "artist": ", ".join(a["name"] for a in item.get("artists", [])),
                "is_playing": cur["is_playing"]}

    result = _try_api(api)
    if result is not None:
        return result
    if not _app_running():
        return "Spotify is not running."
    if SYSTEM == "Darwin":
        ok, out = _osascript(
            'tell application "Spotify" to return (player state as string) & "|" & '
            '(name of current track) & "|" & (artist of current track)')
        if not ok or out.count("|") < 2:
            return "Nothing is playing."
        state, title, artist = out.split("|", 2)
        return {"title": title, "artist": artist, "is_playing": state == "playing"}
    if SYSTEM == "Windows":
        title = _windows_now_playing()
        if not title:
            return "Paused or nothing is playing."
        artist, _, song = title.partition(" - ")
        return {"title": song, "artist": artist, "is_playing": True}
    return "Not supported on this OS."


def track_info() -> dict | None:
    """화면 음악 패널용: 재생 중인 곡 정보. Spotify가 꺼져 있으면 켜지 않고 None (앱 전환 없음)."""
    if not _app_running():
        return None
    if SYSTEM == "Darwin":
        ok, out = _osascript(
            'tell application "Spotify"\n'
            ' set t to current track\n'
            ' return (player state as string) & "\\t" & (name of t) & "\\t" & (artist of t) & "\\t" & '
            '(album of t) & "\\t" & (artwork url of t) & "\\t" & (duration of t) & "\\t" & '
            '(player position as string) & "\\t" & (id of t)\n'
            'end tell')
        parts = out.split("\t")
        if not ok or len(parts) < 8:
            return None
        state, title, artist, album, art, dur, pos, tid = parts[:8]
        try:
            duration, position = int(dur) / 1000, float(pos.replace(",", "."))
        except ValueError:
            duration, position = 0.0, 0.0
        return {"playing": state == "playing", "title": title, "artist": artist, "album": album,
                "art": art, "duration": duration, "position": position, "id": tid}
    if SYSTEM == "Windows":
        title = _windows_now_playing()
        if not title:
            return {"playing": False, "title": "", "artist": ""}
        artist, _, song = title.partition(" - ")
        return {"playing": True, "title": song, "artist": artist, "album": "", "art": "",
                "duration": 0, "position": 0, "id": title}
    return None
