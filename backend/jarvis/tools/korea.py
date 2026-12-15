"""한국 생활 정보: 날씨·미세먼지(Open-Meteo, 키 불필요), 지하철 실시간 도착(서울 열린데이터),
장소 검색·자동차 소요시간(카카오, KAKAO_REST_API_KEY 필요), 대중교통 길찾기(ODsay)."""

import logging
from functools import lru_cache

import httpx

from .. import events, location
from ..config import KAKAO_REST_API_KEY, LOCATION, ODSAY_API_KEY, SEOUL_API_KEY
from . import mcp

log = logging.getLogger("jarvis.korea")
logging.getLogger("httpx").setLevel(logging.WARNING)
http = httpx.Client(timeout=10, headers={"User-Agent": "jarvis-voice-assistant/0.1"})

WMO = {
    0: "맑음", 1: "대체로 맑음", 2: "구름 조금", 3: "흐림", 45: "안개", 48: "짙은 안개",
    51: "약한 이슬비", 53: "이슬비", 55: "강한 이슬비", 61: "약한 비", 63: "비", 65: "강한 비",
    66: "어는 비", 67: "강한 어는 비", 71: "약한 눈", 73: "눈", 75: "많은 눈", 77: "싸락눈",
    80: "소나기", 81: "강한 소나기", 82: "매우 강한 소나기", 85: "눈 소나기", 86: "강한 눈 소나기",
    95: "뇌우", 96: "우박 동반 뇌우", 99: "강한 우박 동반 뇌우",
}

SUBWAY_LINES = {
    "1001": "1호선", "1002": "2호선", "1003": "3호선", "1004": "4호선", "1005": "5호선", "1006": "6호선",
    "1007": "7호선", "1008": "8호선", "1009": "9호선", "1032": "GTX-A", "1061": "중앙선", "1063": "경의중앙선",
    "1065": "공항철도", "1067": "경춘선", "1075": "수인분당선", "1077": "신분당선", "1081": "경강선",
    "1092": "우이신설선", "1093": "서해선", "1094": "신림선",
}


def _map(kind: str, **data) -> None:
    """화면 지도에 진행 상황을 보낸다 (위치 확인 → 데이터 조회 → 결과)."""
    try:
        events.emit("map", kind=kind, **data)
    except Exception:
        log.exception("map event failed")


def _kakao_headers() -> dict:
    return {"Authorization": f"KakaoAK {KAKAO_REST_API_KEY}"}


def _kakao_place(query: str) -> dict | None:
    r = http.get("https://dapi.kakao.com/v2/local/search/keyword.json",
                 params={"query": query, "size": 1}, headers=_kakao_headers())
    r.raise_for_status()
    docs = r.json()["documents"]
    return docs[0] if docs else None


@lru_cache(maxsize=64)
def _geocode(place: str) -> tuple[float, float, str]:
    """지명 → (위도, 경도, 표시 이름). 카카오 키가 있으면 카카오, 없으면 OpenStreetMap(한글 지명 지원)."""
    if KAKAO_REST_API_KEY:
        # 지역명(시/구/동)은 주소 검색이 정확하고, 장소명(강남역, 코엑스)은 키워드 검색으로
        r = http.get("https://dapi.kakao.com/v2/local/search/address.json",
                     params={"query": place, "size": 1}, headers=_kakao_headers())
        docs = r.json().get("documents") if r.status_code == 200 else None
        if docs:
            return float(docs[0]["y"]), float(docs[0]["x"]), docs[0]["address_name"]
        doc = _kakao_place(place)
        if doc:
            return float(doc["y"]), float(doc["x"]), doc["place_name"]
    r = http.get("https://nominatim.openstreetmap.org/search",
                 params={"q": place, "format": "json", "limit": 1, "accept-language": "ko", "countrycodes": "kr"})
    results = r.json()
    if not results:  # 해외 지명
        r = http.get("https://nominatim.openstreetmap.org/search",
                     params={"q": place, "format": "json", "limit": 1, "accept-language": "ko"})
        results = r.json()
    if results:
        g = results[0]
        return float(g["lat"]), float(g["lon"]), g["display_name"].split(",")[0]
    raise ValueError(f"위치를 찾지 못했습니다: {place}")


def _grade(value: float | None, bounds: tuple[int, int, int]) -> str:
    if value is None:
        return "정보 없음"
    good, normal, bad = bounds
    return "좋음" if value <= good else "보통" if value <= normal else "나쁨" if value <= bad else "매우 나쁨"


@mcp.tool()
def weather(location: str = "", days: int = 1) -> dict | str:
    """Current weather, today's/upcoming forecast and fine dust (미세먼지 PM10, 초미세먼지 PM2.5, Korean grades)
    for a place name (Korean ok, e.g. '서울', '부산', '강남구'). Leave location empty for the user's current location.
    Prefer this over web search for weather questions. days = 1-7 forecast days."""
    return get_weather(location, days, show=True)


def _resolve(place: str) -> tuple[float, float, str]:
    """장소 이름 → 좌표. 비어 있으면 현재 위치, 그것도 없으면 기본 지역."""
    if not place:
        cur = location.current()
        if cur:
            return cur["lat"], cur["lon"], cur.get("name") or "현재 위치"
    return _geocode(place or LOCATION)


def get_weather(place: str = "", days: int = 1, show: bool = False) -> dict | str:
    """show=True면 화면 지도에 위치·날씨를 그린다 (화면 위젯 갱신 때는 False)."""
    if show:
        _map("start", task="weather", title=f"{place or location.here_name()} 날씨")
    try:
        lat, lon, name = _resolve(place)
    except ValueError as e:
        return str(e)
    if show:
        _map("locate", lat=lat, lon=lon, label=name, role="target")
    days = max(1, min(7, days))
    w = http.get("https://api.open-meteo.com/v1/forecast", params={
        "latitude": lat, "longitude": lon, "timezone": "auto", "forecast_days": days,
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m,precipitation",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,precipitation_sum",
        "hourly": "temperature_2m,precipitation_probability,weather_code",
    }).json()
    aq = http.get("https://air-quality-api.open-meteo.com/v1/air-quality", params={
        "latitude": lat, "longitude": lon, "timezone": "auto", "current": "pm10,pm2_5",
    }).json().get("current", {})

    cur = w["current"]
    now_hour = cur["time"][:13]
    hourly = w["hourly"]
    start = next((i for i, t in enumerate(hourly["time"]) if t[:13] >= now_hour), 0)
    next_hours = [
        {"time": hourly["time"][i][11:16], "temp": hourly["temperature_2m"][i],
         "rain_chance": hourly["precipitation_probability"][i], "sky": WMO.get(hourly["weather_code"][i], "")}
        for i in range(start, min(start + 12, len(hourly["time"])), 3)
    ]
    d = w["daily"]
    if show:
        _map("weather", lat=lat, lon=lon, place=name, temp=cur["temperature_2m"],
             feels=cur["apparent_temperature"], sky=WMO.get(cur["weather_code"], ""),
             humidity=cur["relative_humidity_2m"], wind=cur["wind_speed_10m"],
             pm10=_grade(aq.get("pm10"), (30, 80, 150)), pm25=_grade(aq.get("pm2_5"), (15, 35, 75)),
             hours=[{"time": h["time"], "temp": h["temp"], "rain": h["rain_chance"]} for h in next_hours])
    return {
        "place": name,
        "now": {"sky": WMO.get(cur["weather_code"], ""), "temp": cur["temperature_2m"],
                "feels_like": cur["apparent_temperature"], "humidity": cur["relative_humidity_2m"],
                "wind_kmh": cur["wind_speed_10m"], "precipitation_mm": cur["precipitation"]},
        "next_12h": next_hours,
        "daily": [{"date": d["time"][i], "sky": WMO.get(d["weather_code"][i], ""),
                   "max": d["temperature_2m_max"][i], "min": d["temperature_2m_min"][i],
                   "rain_chance": d["precipitation_probability_max"][i], "rain_mm": d["precipitation_sum"][i]}
                  for i in range(len(d["time"]))],
        "fine_dust": {"pm10": aq.get("pm10"), "pm10_grade": _grade(aq.get("pm10"), (30, 80, 150)),
                      "pm2_5": aq.get("pm2_5"), "pm2_5_grade": _grade(aq.get("pm2_5"), (15, 35, 75))},
    }


@mcp.tool()
def subway_arrivals(station: str, line: str = "") -> list[dict] | str:
    """Real-time Seoul metro arrivals at a station (e.g. '강남', '서울역' → use '서울'). line optional filter like '2호선'."""
    if not SEOUL_API_KEY:
        return "Seoul subway API key is not set (SEOUL_API_KEY). Use web search instead."
    station = station.removesuffix("역") if station != "서울역" else "서울"
    _map("start", task="subway", title=f"{station}역 실시간 도착")
    spot = None
    if KAKAO_REST_API_KEY:
        try:
            spot = _kakao_place(f"{station}역")
        except Exception:
            spot = None
        if spot:
            _map("locate", lat=float(spot["y"]), lon=float(spot["x"]), label=f"{station}역", role="target")
    r = http.get(f"http://swopenapi.seoul.go.kr/api/subway/{SEOUL_API_KEY}/json/realtimeStationArrival/0/20/{station}")
    data = r.json()
    rows = data.get("realtimeArrivalList")
    if not rows:
        msg = data.get("errorMessage", {}).get("message") or data.get("message", "")
        return f"도착 정보를 찾지 못했습니다 ({station}). {msg}"
    out = []
    for row in rows:
        line_name = SUBWAY_LINES.get(row.get("subwayId", ""), row.get("subwayId", ""))
        if line and line.replace(" ", "") not in line_name:
            continue
        secs = int(row.get("barvlDt") or 0)
        out.append({"line": line_name, "direction": row.get("trainLineNm"), "status": row.get("arvlMsg2"),
                    "current_location": row.get("arvlMsg3"), "minutes": round(secs / 60) if secs else None})
    if spot:
        _map("subway", lat=float(spot["y"]), lon=float(spot["x"]), station=f"{station}역",
             arrivals=[{k: a[k] for k in ("line", "direction", "status", "minutes")} for a in out[:6]])
    return out


@mcp.tool()
def place_search(query: str, near: str = "") -> list[dict] | str:
    """Search places in Korea via Kakao Map (restaurants, cafes, hospitals, pharmacies, addresses).
    near = an area name to search around (e.g. '강남역'); results sorted by distance when given.
    Leave near empty for places near the user's current location ("근처 약국")."""
    if not KAKAO_REST_API_KEY:
        return "Kakao API key is not set (KAKAO_REST_API_KEY). Use web search instead."
    _map("start", task="places", title=f"{near + ' ' if near else ''}{query} 검색")
    params: dict = {"query": query, "size": 5}
    here = location.current() if not near else None
    if here:  # 장소를 말하지 않으면 현재 위치 기준으로 가까운 결과가 위로 (거리도 함께 나옴)
        params.update(x=here["lon"], y=here["lat"])
        _map("locate", lat=here["lat"], lon=here["lon"], label="현재 위치", role="me")
    if near:
        center = _kakao_place(near)
        if center:
            params.update(x=center["x"], y=center["y"], radius=3000, sort="distance")
            _map("locate", lat=float(center["y"]), lon=float(center["x"]), label=near, role="center")
    r = http.get("https://dapi.kakao.com/v2/local/search/keyword.json", params=params, headers=_kakao_headers())
    r.raise_for_status()
    docs = r.json()["documents"]
    _map("places", items=[{"name": d["place_name"], "lat": float(d["y"]), "lon": float(d["x"]),
                           "category": d["category_name"].split(" > ")[-1],
                           "distance": int(d["distance"]) if d.get("distance") else None} for d in docs])
    return [{"name": d["place_name"], "category": d["category_name"].split(" > ")[-1],
             "address": d["road_address_name"] or d["address_name"], "phone": d["phone"],
             "distance_m": d.get("distance") or None} for d in docs]


@mcp.tool()
def driving_time(origin: str, destination: str) -> dict | str:
    """Car travel time with current traffic, distance, taxi fare and tolls between two places in Korea (Kakao Navi).
    Leave origin empty to start from the user's current location."""
    if not KAKAO_REST_API_KEY:
        return "Kakao API key is not set (KAKAO_REST_API_KEY). Use web search instead."
    _map("start", task="route", title=f"{origin or location.here_name()} → {destination}")
    here = location.current() if not origin else None
    a = ({"x": here["lon"], "y": here["lat"], "place_name": here.get("name") or "현재 위치"} if here
         else _kakao_place(origin or LOCATION))
    if a:
        _map("locate", lat=float(a["y"]), lon=float(a["x"]), label=a["place_name"], role="origin")
    b = _kakao_place(destination)
    if b:
        _map("locate", lat=float(b["y"]), lon=float(b["x"]), label=b["place_name"], role="destination")
    if not a or not b:
        return "출발지나 도착지를 찾지 못했습니다."
    r = http.get("https://apis-navi.kakaomobility.com/v1/directions", headers=_kakao_headers(),
                 params={"origin": f"{a['x']},{a['y']}", "destination": f"{b['x']},{b['y']}"})
    r.raise_for_status()
    route = r.json()["routes"][0]
    if route.get("result_code") != 0:
        return route.get("result_msg", "경로를 찾지 못했습니다.")
    s = route["summary"]
    path: list[list[float]] = []
    for sec in route.get("sections", []):
        for road in sec.get("roads", []):
            v = road.get("vertexes", [])
            path += [[v[i], v[i + 1]] for i in range(0, len(v) - 1, 2)]
    step = max(1, len(path) // 400)  # 화면용으로 400점 이하로 줄이기
    path = path[::step] + path[-1:]
    _map("route", path=path, minutes=round(s["duration"] / 60), km=round(s["distance"] / 1000, 1),
         fare=s["fare"]["taxi"], toll=s["fare"]["toll"], origin=a["place_name"], destination=b["place_name"])
    return {"from": a["place_name"], "to": b["place_name"], "minutes": round(s["duration"] / 60),
            "km": round(s["distance"] / 1000, 1), "taxi_fare_won": s["fare"]["taxi"], "toll_won": s["fare"]["toll"]}


TRAFFIC = {1: "지하철", 2: "버스", 3: "도보"}


def _commute_place(name: str) -> dict | None:
    """'집'·'회사'는 저장된 출퇴근 주소로."""
    import json, pathlib
    key = {"집": "home", "우리집": "home", "회사": "work", "직장": "work", "사무실": "work"}.get(name.strip())
    if not key:
        return None
    try:
        c = json.loads((pathlib.Path(__file__).resolve().parents[2] / "data" / "commute.json").read_text())
        p = c.get(key) or {}
        if p.get("x") and p.get("y"):
            return {"x": p["x"], "y": p["y"], "place_name": p.get("name") or name}
    except Exception:
        log.exception("commute.json read failed")
    return None


def _odsay_routes(a: dict, b: dict) -> list[dict]:
    r = http.get("https://api.odsay.com/v1/api/searchPubTransPathT",
                 params={"SX": a["x"], "SY": a["y"], "EX": b["x"], "EY": b["y"], "apiKey": ODSAY_API_KEY},
                 headers={"Referer": "http://localhost"})
    r.raise_for_status()
    d = r.json()
    if "error" in d:
        err = d["error"]
        err = err[0] if isinstance(err, list) else err
        raise RuntimeError(f"ODsay: {err.get('message') or err.get('msg') or err}")
    return d["result"]["path"]


def _describe(path: dict) -> tuple[list[str], list[list[float]]]:
    steps, pts = [], []
    for sp in path["subPath"]:
        t = sp["trafficType"]
        if t == 3:
            if sp.get("sectionTime"):
                steps.append(f"도보 {sp['sectionTime']}분")
            continue
        lane = (sp.get("lane") or [{}])[0]
        name = lane.get("name") or lane.get("busNo") or TRAFFIC[t]
        if t == 2:
            name = f"{lane.get('busNo', '')}번 버스"
        steps.append(f"{name} {sp.get('startName')}→{sp.get('endName')} ({sp.get('stationCount', 0)}정거장, {sp['sectionTime']}분)")
        for st in (sp.get("passStopList") or {}).get("stations", []):
            pts.append([float(st["x"]), float(st["y"])])
    return steps, pts


@mcp.tool()
def transit_route(origin: str, destination: str) -> dict | str:
    """Public transit (subway/bus) directions and travel time in Korea (ODsay): best route, transfers, fare, steps.
    '집' and '회사' mean the user's saved home/work addresses. Leave origin empty to start from the current location.
    Shows the route on the JARVIS map. For car/taxi use driving_time."""
    if not ODSAY_API_KEY:
        return "ODsay API key is not set (ODSAY_API_KEY)."
    if not KAKAO_REST_API_KEY:
        return "Kakao API key is not set (KAKAO_REST_API_KEY)."
    _map("start", task="route", title=f"{origin or location.here_name()} → {destination} (대중교통)")
    a = _commute_place(origin) if origin else None
    if not a and not origin:
        here = location.current()
        if here:
            a = {"x": here["lon"], "y": here["lat"], "place_name": here.get("name") or "현재 위치"}
    a = a or _kakao_place(origin or LOCATION)
    b = _commute_place(destination) or _kakao_place(destination)
    if a:
        _map("locate", lat=float(a["y"]), lon=float(a["x"]), label=a["place_name"], role="origin")
    if b:
        _map("locate", lat=float(b["y"]), lon=float(b["x"]), label=b["place_name"], role="destination")
    if not a or not b:
        return "출발지나 도착지를 찾지 못했습니다."
    try:
        paths = _odsay_routes(a, b)
    except Exception as e:
        log.warning("odsay failed: %s", e)
        return f"대중교통 경로를 찾지 못했습니다: {e}"
    if not paths:
        return "대중교통 경로가 없습니다."
    paths.sort(key=lambda p: p["info"]["totalTime"])
    out = []
    for p in paths[:3]:
        i = p["info"]
        steps, _ = _describe(p)
        out.append({"minutes": i["totalTime"], "fare_won": i.get("payment"),
                    "transfers": i.get("busTransitCount", 0) + i.get("subwayTransitCount", 0) - 1,
                    "walk_m": i.get("totalWalk"), "steps": steps})
    best = paths[0]
    steps, pts = _describe(best)
    path = [[float(a["x"]), float(a["y"])]] + pts + [[float(b["x"]), float(b["y"])]]
    _map("route", mode="transit", path=path, minutes=best["info"]["totalTime"],
         km=round(best["info"].get("totalDistance", 0) / 1000, 1), fare=best["info"].get("payment"),
         transfers=out[0]["transfers"], steps=steps, origin=a["place_name"], destination=b["place_name"])
    return {"from": a["place_name"], "to": b["place_name"], "routes": out}


@mcp.tool()
def show_map(place: str = "") -> dict | str:
    """Show a place on the JARVIS screen's map (Kakao Map) and return its address.
    Use for ANY "지도 보여줘 / 어디야 / 위치 알려줘 / 찾아줘" about a place, landmark, address or region.
    Leave place empty for the user's current location. This is the default way to show maps:
    never open a map website in the browser unless the user explicitly asks for the browser."""
    if not place.strip():
        return current_location()
    lat = lon = None
    name, address, category, phone, zoom = place, "", "", "", 16
    if KAKAO_REST_API_KEY:
        # 지역(시/구/동)은 주소 검색, 장소(강남역, 코엑스)는 키워드 검색
        r = http.get("https://dapi.kakao.com/v2/local/search/address.json",
                     params={"query": place, "size": 1}, headers=_kakao_headers())
        docs = r.json().get("documents") if r.status_code == 200 else None
        if docs:
            d = docs[0]
            lat, lon, name, address, zoom = float(d["y"]), float(d["x"]), d["address_name"], d["address_name"], 13.5
            if d.get("address_type") in ("REGION_ADDR", "ROAD_ADDR") and d.get("road_address"):
                zoom = 16  # 번지까지 있는 정확한 주소
        else:
            d = _kakao_place(place)
            if d:
                lat, lon, name = float(d["y"]), float(d["x"]), d["place_name"]
                address = d["road_address_name"] or d["address_name"]
                category, phone = d["category_name"].split(" > ")[-1], d["phone"]
    if lat is None:
        try:
            lat, lon, name = _geocode(place)
            address, zoom = name, 13.5
        except Exception:
            return f"'{place}' 위치를 찾지 못했습니다."
    _map("start", task="spot", title=f"{name} 위치")
    _map("locate", lat=lat, lon=lon, label=name, role="target")
    _map("spot", lat=lat, lon=lon, name=name, address=address, category=category, phone=phone, zoom=zoom)
    return {"name": name, "address": address, "category": category, "phone": phone,
            "lat": round(lat, 5), "lon": round(lon, 5), "shown_on_screen": True}


@mcp.tool()
def current_location() -> dict | str:
    """The user's current location (from the JARVIS screen's location permission) and shows it on the map.
    Use for "내 위치 어디야?", "여기 어디야?"."""
    cur = location.current()
    if not cur:
        return ("Current location is unknown: the JARVIS screen has not shared it. Ask the user to allow "
                f"location access in the browser. Default area is {LOCATION}.")
    name = cur.get("name") or "현재 위치"
    _map("start", task="location", title="현재 위치")
    _map("locate", lat=cur["lat"], lon=cur["lon"], label=name, role="me")
    _map("here", lat=cur["lat"], lon=cur["lon"], name=name, accuracy=round(cur.get("accuracy") or 0))
    return {"area": name, "lat": round(cur["lat"], 5), "lon": round(cur["lon"], 5),
            "accuracy_m": round(cur.get("accuracy") or 0)}
