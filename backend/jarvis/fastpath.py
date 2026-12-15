"""Claude 없이 바로 처리하는 명령.

짧고 뜻이 분명한 명령(시간, 볼륨, 음악, 타이머, 날씨, 사용량, 잘게)은 자비스가 직접 처리한다.
- Claude 사용 한도를 아끼고, 한도에 걸려 있어도 동작한다.
- 1초 안에 대답한다.
조금이라도 애매하면(조건·이름·문장이 길면) None 을 돌려 Claude 에게 넘긴다.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import Callable

log = logging.getLogger("jarvis.fastpath")

MAX_LEN = 22  # 이보다 긴 말은 Claude 에게 (복합 요청일 가능성)

_KO_NUM = {"한": 1, "하나": 1, "두": 2, "둘": 2, "세": 3, "셋": 3, "네": 4, "넷": 4, "다섯": 5, "여섯": 6,
           "일곱": 7, "여덟": 8, "아홉": 9, "열": 10, "십": 10, "이십": 20, "삼십": 30, "십오": 15, "오": 5}

# "잘게"를 처리할 곳 (server 가 연결): fn() -> 말할 문장
sleep_hook: Callable[[], str] | None = None


def _norm(text: str) -> str:
    return re.sub(r"[\s.,!?~·]+", "", text.strip())


def _num(s: str) -> float | None:
    s = s.strip()
    if re.fullmatch(r"\d+(\.\d+)?", s):
        return float(s)
    return float(_KO_NUM[s]) if s in _KO_NUM else None


def _weather_speech(day: int) -> str:
    from .tools import korea
    r = korea.weather("", 2)
    if isinstance(r, str):
        return r
    place = r.get("place", "")
    if day == 0:
        n, d = r["now"], r["daily"][0]
        s = (f"지금 {place}은 {n['sky']}, {round(n['temp'])}도이고 체감 {round(n['feels_like'])}도예요. "
             f"오늘은 최고 {round(d['max'])}도, 최저 {round(d['min'])}도예요.")
        rain = max([h.get("rain_chance", 0) for h in r.get("next_12h", [])] + [d.get("rain_chance", 0)])
    else:
        d = r["daily"][1]
        s = f"내일 {place}은 {d['sky']}, 최고 {round(d['max'])}도, 최저 {round(d['min'])}도예요."
        rain = d.get("rain_chance", 0)
    if rain >= 50:
        s += f" 비 올 확률이 {rain}%라 우산 챙기세요."
    fd = r.get("fine_dust") or {}
    if fd.get("pm10_grade") and day == 0:
        s += f" 미세먼지는 {fd['pm10_grade']}이에요."
    return s


def handle(text: str) -> str | None:
    """처리했으면 말할 문장, 아니면 None."""
    t = _norm(text)
    if not t or len(t) > MAX_LEN:
        return None
    from . import study
    if study.pending() and re.match(r"다음|이전|넘겨|스킵|그만|멈춰|정지|\d", t):
        return None  # 퀴즈 중: "다음"은 다음 곡이 아니라 다음 문제
    try:
        return _route(t)
    except Exception:
        log.exception("fastpath failed for %r", text)
        return None


def _route(t: str) -> str | None:
    from .tools import spotify, system
    from . import usage

    # 시간·날짜
    if re.fullmatch(r"(지금)?몇시(야|예요|에요|지|니)?", t):
        n = datetime.now()
        ap = "오전" if n.hour < 12 else "오후"
        return f"지금은 {ap} {n.hour % 12 or 12}시 {n.minute}분이에요."
    if re.fullmatch(r"(오늘)?(며칠|몇일|날짜|무슨요일)(이야|야|예요|이에요|지)?", t):
        n = datetime.now()
        return f"오늘은 {n.month}월 {n.day}일 {'월화수목금토일'[n.weekday()]}요일이에요."

    # 사용량
    if re.fullmatch(r"(클로드|claude)?(사용량|한도|토큰)(얼마나?|얼마남았어|남았어|어때|확인|알려줘)?(남았어|야)?", t, re.I):
        return usage.speech()

    # 볼륨
    m = re.fullmatch(r"(볼륨|소리|음량)(을|를)?(\d{1,3})(으로|로)?(해줘|맞춰줘|바꿔줘|해)?", t)
    if m:
        v = max(0, min(100, int(m.group(3))))
        system.set_volume(level=v)
        return f"볼륨을 {v}으로 맞췄어요."
    m = re.fullmatch(r"(볼륨|소리|음량)(을|를)?(좀|조금|많이)?(키워|올려|높여|크게|줄여|낮춰|내려|작게)(줘|줄래)?", t)
    if m:
        cur = re.search(r"volume:?\s*(\d+)", system.get_volume() or "")
        cur_v = int(cur.group(1)) if cur else 50
        step = 20 if m.group(3) == "많이" else 10
        up = m.group(4) in ("키워", "올려", "높여", "크게")
        v = max(0, min(100, cur_v + (step if up else -step)))
        system.set_volume(level=v)
        return f"볼륨 {v}."
    if re.fullmatch(r"(음소거|소리꺼|조용히해)(줘)?", t):
        system.set_volume(mute=True)
        return "음소거했어요."
    if re.fullmatch(r"(음소거해제|소리켜)(줘)?", t):
        system.set_volume(mute=False)
        return "소리를 다시 켰어요."

    # 음악 (곡 이름이 들어간 재생 요청은 Claude 에게)
    if re.fullmatch(r"(다음|다음곡|다음노래|넘겨|스킵)(으로|해|해줘|넘겨줘|틀어줘)?", t):
        spotify.spotify_control("next")
        return "다음 곡."
    if re.fullmatch(r"(이전|이전곡|이전노래|전곡)(으로|해|해줘|틀어줘)?", t):
        spotify.spotify_control("previous")
        return "이전 곡."
    if re.fullmatch(r"(음악|노래)?(멈춰|정지|일시정지|꺼|그만)(줘|해줘)?", t):
        spotify.spotify_control("pause")
        return "멈췄어요."
    if re.fullmatch(r"(음악|노래)?(다시)?(재생|틀어|이어서)(줘|해줘)?", t) and ("다시" in t or "음악" in t or "노래" in t or t.startswith("재생")):
        spotify.spotify_control("resume")
        return "다시 재생할게요."
    if re.fullmatch(r"(지금)?(나오는|이|이거)(노래|곡)(뭐야|제목|뭐지|알려줘)?", t):
        r = spotify.spotify_now_playing()
        if isinstance(r, dict) and r.get("title"):
            return f"{r.get('artist', '')}의 {r['title']}이에요."
        return None

    # 타이머: "5분 타이머", "타이머 3분", "30초 타이머"
    m = re.fullmatch(r"(타이머)?(\d+|[가-힣]{1,2})(분|초)(타이머)?(맞춰줘|맞춰|켜줘|해줘|설정해줘)?", t)
    if m and ("타이머" in t):
        n = _num(m.group(2))
        if n:
            mins, secs = (n, 0) if m.group(3) == "분" else (0, n)
            system.set_timer(minutes=mins, seconds=secs)
            return f"{int(n)}{m.group(3)} 타이머를 맞췄어요."

    # 날씨 (장소가 붙으면 Claude 에게)
    if re.fullmatch(r"(오늘)?날씨(어때|어때요|알려줘|는)?", t):
        return _weather_speech(0)
    if re.fullmatch(r"내일날씨(어때|어때요|알려줘|는)?", t):
        return _weather_speech(1)

    # 잘게
    if re.fullmatch(r"(나)?(잘게|자러갈게|잘자|굿나잇|잘께)(요)?", t) and sleep_hook:
        return sleep_hook()
    return None


def limited_reply(until_speech: str) -> str:
    return (f"지금 Claude 사용 한도에 걸려서 이 질문에는 답할 수 없어요. {until_speech}에 풀려요. "
            "그동안 시간, 날씨, 볼륨, 음악, 타이머 같은 간단한 명령과 자동 알림은 계속 돼요.")
