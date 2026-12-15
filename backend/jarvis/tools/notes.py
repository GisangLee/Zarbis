"""메모: 마크다운 파일로 저장 (기본 backend/data/notes, JARVIS_NOTES_DIR로 Obsidian 볼트 등 지정 가능)."""

import re
import time

from ..config import NOTES_DIR
from . import mcp

NOTES_DIR.mkdir(parents=True, exist_ok=True)


def _slug(title: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "", title).strip()[:60] or time.strftime("note-%Y%m%d-%H%M%S")


@mcp.tool()
def notes_add(title: str, content: str) -> str:
    """Save a note. If a note with the same title exists, the content is appended to it."""
    path = NOTES_DIR / f"{_slug(title)}.md"
    stamp = time.strftime("%Y-%m-%d %H:%M")
    if path.exists():
        with path.open("a", encoding="utf-8") as f:
            f.write(f"\n\n_{stamp}_\n{content}\n")
        return f"Appended to note '{path.stem}'."
    path.write_text(f"# {title}\n\n_{stamp}_\n{content}\n", encoding="utf-8")
    return f"Saved note '{path.stem}'."


@mcp.tool()
def notes_search(query: str = "") -> list[dict]:
    """Find notes whose title or content contains the query (empty = list recent notes)."""
    notes = sorted(NOTES_DIR.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
    out = []
    for p in notes:
        text = p.read_text(encoding="utf-8", errors="replace")
        if query.lower() in (p.stem + text).lower():
            out.append({"title": p.stem, "modified": time.strftime("%Y-%m-%d", time.localtime(p.stat().st_mtime)),
                        "preview": text[:200]})
        if len(out) >= 10:
            break
    return out


@mcp.tool()
def notes_read(title: str) -> str:
    """Read the full content of a note by its title."""
    path = NOTES_DIR / f"{_slug(title)}.md"
    if not path.exists():
        return "No such note. Use notes_search to find the exact title."
    return path.read_text(encoding="utf-8", errors="replace")[:4000]
