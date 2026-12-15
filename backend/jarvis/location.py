"""현재 위치: 자비스 화면(브라우저)이 위치 권한으로 얻은 좌표를 WebSocket으로 보내 준다.

날씨·길찾기 출발지·주변 장소 검색은 장소를 따로 말하지 않으면 이 위치를 쓴다.
위치를 못 받았거나 오래됐으면 .env의 JARVIS_LOCATION(기본 서울)을 쓴다.
좌표는 이 컴퓨터 메모리에만 두고, 동네 이름을 알아낼 때만 카카오(없으면 OpenStreetMap)에 보낸다.
"""

import logging
import math
import threading
import time

from .config import KAKAO_REST_API_KEY, LOCATION

log = logging.getLogger("jarvis.location")

MAX_AGE = 30 * 60  # 30분 넘은 위치는 쓰지 않는다
_state: dict = {}
_lock = threading.Lock()


def _distance_m(a: dict, lat: float, lon: float) -> float:
    dy = (a["lat"] - lat) * 111_000
    dx = (a["lon"] - lon) * 111_000 * math.cos(math.radians(lat))
    return math.hypot(dx, dy)


def _reverse_geocode(lat: float, lon: float) -> str:
    from .tools.korea import http, _kakao_headers
    try:
        if KAKAO_REST_API_KEY:
            r = http.get("https://dapi.kakao.com/v2/local/geo/coord2regioncode.json",
                         params={"x": lon, "y": lat}, headers=_kakao_headers())
            docs = r.json().get("documents", []) if r.status_code == 200 else []
            doc = next((d for d in docs if d.get("region_type") == "H"), docs[0] if docs else None)
            if doc:
                return " ".join(x for x in (doc["region_1depth_name"], doc["region_2depth_name"],
                                            doc["region_3depth_name"]) if x)
        r = http.get("https://nominatim.openstreetmap.org/reverse",
                     params={"lat": lat, "lon": lon, "format": "json", "accept-language": "ko", "zoom": 16})
        a = r.json().get("address", {})
        parts = [a.get("city") or a.get("province"), a.get("borough") or a.get("county"),
                 a.get("suburb") or a.get("quarter") or a.get("neighbourhood")]
        return " ".join(p for p in parts if p) or ""
    except Exception as e:
        log.warning("reverse geocode failed: %s", e)
        return ""


def update(lat: float, lon: float, accuracy: float | None = None) -> None:
    """화면에서 받은 좌표를 저장한다. 200m 이상 움직였을 때만 동네 이름을 다시 찾는다."""
    with _lock:
        need_name = not _state.get("name") or _distance_m(_state, lat, lon) > 200
        _state.update(lat=lat, lon=lon, accuracy=accuracy, ts=time.time())
    if need_name:
        name = _reverse_geocode(lat, lon)
        with _lock:
            _state["name"] = name or _state.get("name", "")
        log.info("current location: %s (±%sm)", name or f"{lat:.4f},{lon:.4f}", round(accuracy or 0))


def current() -> dict | None:
    """최근 위치 {lat, lon, accuracy, name} 또는 None."""
    with _lock:
        if _state and time.time() - _state["ts"] < MAX_AGE:
            return dict(_state)
    return None


def here_name() -> str:
    cur = current()
    return (cur.get("name") or "현재 위치") if cur else LOCATION
