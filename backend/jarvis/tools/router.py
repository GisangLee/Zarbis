"""공유기 점검·연동.

로그인 없이 (공유기 첫 화면만 읽음)
  - 공유기 종류(제조사·모델) 식별
  - 관리자 비밀번호가 공장 기본값인지 (KT GiGA WiFi는 로그인 화면이 기본값 사용 여부를 알려 준다)
  - 관리 페이지가 암호화되지 않은 HTTP인지
로그인이 필요한 기능 (연결된 기기 목록, 차단 등)은 사용자가 바꾼 관리자 계정을
backend/.env 의 ROUTER_USER / ROUTER_PASSWORD 에 넣어 줘야 켜진다.
"""

import base64
import os
import re

import httpx

from . import mcp
from .netguard import _gateway

ROUTER_USER = os.environ.get("ROUTER_USER", "")
ROUTER_PASSWORD = os.environ.get("ROUTER_PASSWORD", "")


def probe() -> dict:
    """공유기 관리 페이지 첫 화면을 읽어 종류와 기본 비밀번호 사용 여부를 판단한다."""
    gw, _ = _gateway()
    if not gw:
        return {"reachable": False}
    info: dict = {"ip": gw, "reachable": False, "model": "", "vendor": "", "admin_url": "",
                  "default_password": None, "https": False}
    try:
        with httpx.Client(timeout=4, follow_redirects=True, verify=False) as c:
            r = c.get(f"http://{gw}/")
    except httpx.HTTPError:
        return info
    info.update(reachable=True, admin_url=str(r.url), https=str(r.url).startswith("https"))
    html = r.text
    title = re.search(r"<title>([^<]*)", html, re.I)
    info["model"] = title.group(1).strip() if title else ""
    if "kt_logo" in html or "GiGA" in html or "ktuser" in html:
        info["vendor"] = "KT"
        # KT 로그인 화면: 기본 비밀번호를 쓰는 동안에는 기본 계정(ktuser/homehub)을 입력칸에 미리 채운다.
        # (if(parseInt(Base64.decode("1"))) 플래그는 보안문자(캡차) 표시용이라 기본 비밀번호 여부가 아니다.)
        pre = re.search(r'Login\.Password\.value\s*=\s*Base64\.decode\("([A-Za-z0-9+/=]*)"\)', html)
        if pre:
            try:
                info["default_password"] = bool(base64.b64decode(pre.group(1)).decode().strip())
            except ValueError:
                pass
    elif "iptime" in html.lower():
        info["vendor"] = "ipTIME"
    elif "U+" in html or "lguplus" in html.lower():
        info["vendor"] = "LG U+"
    elif "skbroadband" in html.lower() or "SK broadband" in html:
        info["vendor"] = "SK브로드밴드"
    return info


def risks(info: dict) -> list[dict]:
    out = []
    if info.get("default_password"):
        out.append({"level": "high",
                    "title": f"공유기({info.get('vendor')} {info.get('model')}) 관리자 비밀번호가 공장 기본값입니다. "
                             "같은 와이파이의 누구나 공유기 설정을 바꿀 수 있어요.",
                    "fix": f"브라우저로 {info.get('admin_url', '')} 에 접속해 로그인한 뒤 관리자 비밀번호를 바꾸세요. "
                           "바꾼 계정을 자비스에 알려 주면 공유기 연동(접속 기기 목록 등)을 켤 수 있어요."})
    if info.get("reachable") and not info.get("https"):
        out.append({"level": "low", "title": "공유기 관리 페이지가 암호화되지 않은 HTTP입니다.",
                    "fix": "관리자 비밀번호를 공용 와이파이에서 입력하지 마세요. 집에서만 접속하세요."})
    return out


@mcp.tool()
def router_check() -> dict:
    """Check the home router (Wi-Fi gateway) without logging in: vendor/model, whether the admin password is
    still the factory default, whether the admin page is unencrypted. Also says whether router integration
    (connected device list) is configured."""
    info = probe()
    return {**info, "risks": risks(info),
            "integration": "configured" if ROUTER_USER and ROUTER_PASSWORD else
            "not configured: after changing the admin password, put ROUTER_USER/ROUTER_PASSWORD in backend/.env"}
