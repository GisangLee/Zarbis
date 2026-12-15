"""귀가 감지·외출 모드 도구."""

from .. import presence
from . import mcp

_SETTINGS = {"away_after_min": int, "greet": bool, "lock_on_leave": bool, "pause_music_on_leave": bool,
             "deep_monitor_when_away": bool, "call_on_alert_when_away": bool}


@mcp.tool()
def home_presence(action: str = "status", phone_ip: str = "", setting: str = "", value: str = "") -> dict | str:
    """Home/away detection by the user's phone on the home Wi-Fi ("귀가 감지", "외출 모드").
    action:
    - 'status': am I home/away, since when, settings.
    - 'register_phone': set up detection. Without phone_ip it returns candidate devices and how to find the phone's
      IP on Android — ask the user for the IP; then call again with phone_ip.
    - 'leave' ("나 나간다", "외출 모드 켜줘") / 'arrive' ("다녀왔어", "나 왔어"): switch now and run the actions.
    - 'set': change a setting. setting one of away_after_min (minutes not seen before 'away'), greet (arrival
      briefing), lock_on_leave, pause_music_on_leave, deep_monitor_when_away, call_on_alert_when_away; value
      'on'/'off' or a number.
    On leaving JARVIS pauses music, locks the screen, turns on packet monitoring and phones the user about high
    security alerts or unknown devices while away. On arrival it greets with a short briefing."""
    if action == "register_phone":
        return presence.register(phone_ip)
    if action in ("leave", "arrive"):
        if not presence.load()["phone_mac"] and action == "arrive":
            pass
        st = presence.set_manual("away" if action == "leave" else "home")
        return f"Switched to {'외출' if st == 'away' else '귀가'} mode; actions are running."
    if action == "set":
        if setting not in _SETTINGS:
            return f"Unknown setting. One of: {', '.join(_SETTINGS)}"
        conv = _SETTINGS[setting]
        v = (value.lower() in ("on", "true", "1", "켜", "켜기", "yes")) if conv is bool else int(value)
        with presence._lock:
            d = presence.load()
            d[setting] = v
            presence.save(d)
        return presence.status()
    return presence.status()
