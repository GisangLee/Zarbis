"""자비스 MCP 서버. FastAPI 백엔드의 /mcp에 붙어 있고, claude -p가 HTTP로 접속해 도구를 쓴다.

도구 모듈을 import하면 각자 @mcp.tool()로 등록된다.
"""

from mcp.server.mcpserver import MCPServer

mcp = MCPServer(
    "jarvis",
    instructions=(
        "Tools for JARVIS, a personal voice assistant: computer control, timers, memory, notes, "
        "Google Calendar/Gmail/Tasks, Spotify, and Korean local info (weather, air quality, subway, places)."
    ),
)

from . import android, audit, calc, mailtools, confirm, deepwatch, disk, docker, files, google, korea, memory, netguard, home, notes, pdf, phone, report, router, schedule, spotify, system  # noqa: E402,F401  (도구 등록)
