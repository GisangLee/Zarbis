"""파일 백신 검사: 다운로드 폴더에 새로 받은 파일을 ClamAV 로 검사하고, 악성이면 격리한 뒤 알린다.

- 1분마다 ~/Downloads 를 훑어 '받기가 끝난' 새 파일(크기가 1분 동안 그대로)만 모아 한 번에 검사.
- 처음 켤 때 이미 있던 파일은 기준선으로 두고 검사하지 않는다 ("다운로드 폴더 전체 검사해줘"로 따로).
- 악성 → ~/.jarvis/quarantine/ 로 옮기고 실행 권한을 없앤다 (지우지 않음). 꺼내기·지우기는 확인 후.
- 바이러스 정보(freshclam)는 하루 한 번 새로 받는다.
상태: data/filescan.json, 격리 기록: data/quarantine.json
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

from .config import DATA_DIR

log = logging.getLogger("jarvis.filescan")
STATE = DATA_DIR / "filescan.json"
QLOG = DATA_DIR / "quarantine.json"
QDIR = Path.home() / ".jarvis" / "quarantine"
WATCH = [Path.home() / "Downloads"]
PARTIAL = (".crdownload", ".download", ".part", ".partial", ".tmp", ".opdownload")
MAX_MB = 400
_lock = threading.Lock()


def _exe(name: str) -> str | None:
    return shutil.which(name) or next((p for p in (f"/opt/homebrew/bin/{name}", f"/usr/local/bin/{name}")
                                       if os.path.exists(p)), None)


def _load(p: Path, default):
    try:
        return json.loads(p.read_text())
    except Exception:
        return default


def _save(p: Path, d) -> None:
    p.write_text(json.dumps(d, ensure_ascii=False, indent=1))
    p.chmod(0o600)


def _files() -> dict[str, tuple[float, int]]:
    out = {}
    for root in WATCH:
        if not root.exists():
            continue
        for dirpath, dirs, names in os.walk(root):
            dirs[:] = [x for x in dirs if not x.startswith(".") and not x.endswith(".app")]
            for n in names:
                if n.startswith(".") or n.endswith(PARTIAL):
                    continue
                p = os.path.join(dirpath, n)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                out[p] = (st.st_mtime, st.st_size)
    return out


def clamscan(paths: list[str], timeout: int = 900) -> tuple[list[tuple[str, str]], str]:
    """[(경로, 악성코드 이름)], 오류 메시지."""
    exe = _exe("clamscan")
    if not exe:
        return [], "ClamAV(clamscan)가 설치돼 있지 않아요."
    p = subprocess.run([exe, "-r", "-i", "--no-summary", f"--max-filesize={MAX_MB}M", f"--max-scansize={MAX_MB}M",
                        "--", *paths], capture_output=True, text=True, timeout=timeout)
    hits = []
    for line in p.stdout.splitlines():
        if line.endswith(" FOUND") and ": " in line:
            path, sig = line[:-6].rsplit(": ", 1)
            hits.append((path, sig.strip()))
    err = "" if p.returncode in (0, 1) else (p.stderr.strip().splitlines() or ["검사 오류"])[-1][:200]
    return hits, err


def _quarantine(path: str, sig: str) -> dict:
    QDIR.mkdir(parents=True, exist_ok=True)
    QDIR.chmod(0o700)
    qid = f"q{int(time.time() * 1000) % 10**10}"
    dest = QDIR / f"{qid}_{Path(path).name}"
    shutil.move(path, dest)
    dest.chmod(0o400)  # 읽기만, 실행 불가
    rec = {"id": qid, "name": Path(path).name, "from": path, "at": time.strftime("%Y-%m-%d %H:%M"),
           "threat": sig, "stored": str(dest)}
    q = _load(QLOG, [])
    q.append(rec)
    _save(QLOG, q)
    return rec


def _alert(recs: list[dict]) -> None:
    from . import notify
    names = ", ".join(f"{r['name']}({r['threat']})" for r in recs[:3])
    more = f" 외 {len(recs) - 3}개" if len(recs) > 3 else ""
    notify.deliver("🦠 악성 파일 격리",
                   f"다운로드한 파일에서 악성코드를 찾아 격리했어요: {names}{more}. 열지 않았다면 괜찮아요. "
                   "이미 열었다면 \"보안 검사해줘\"라고 말씀해 주세요.", background=True)


def handle_hits(hits: list[tuple[str, str]]) -> list[dict]:
    recs = []
    for path, sig in hits:
        try:
            recs.append(_quarantine(path, sig))
        except Exception:
            log.exception("quarantine failed: %s", path)
    if recs:
        log.warning("quarantined %d file(s)", len(recs))
        _alert(recs)
    return recs


def update_db() -> str:
    exe = _exe("freshclam")
    if not exe:
        return "freshclam 없음"
    p = subprocess.run([exe, "--quiet"], capture_output=True, text=True, timeout=600)
    return "ok" if p.returncode == 0 else (p.stderr.strip().splitlines() or ["실패"])[-1][:200]


def tick() -> None:
    """서버 루프에서 1분마다."""
    if not _lock.acquire(blocking=False):
        return
    try:
        d = _load(STATE, {})
        now = time.time()
        cur = _files()
        if "seen" not in d:  # 처음: 기준선만 잡음
            d.update(seen={p: v[0] for p, v in cur.items()}, pending={}, db_updated=0, scanned=0)
            _save(STATE, d)
            log.info("filescan baseline: %d files", len(cur))
            return
        seen, pending = d["seen"], d.get("pending", {})
        ready = []
        for p, (mt, size) in cur.items():
            if seen.get(p) == mt:
                continue
            prev = pending.get(p)
            if prev and prev[1] == size and now - prev[0] >= 50:  # 1분 동안 크기가 그대로 → 다 받음
                ready.append(p)
                pending.pop(p, None)
            elif not prev or prev[1] != size:
                pending[p] = [now, size]
        for p in list(pending):
            if p not in cur:
                pending.pop(p)
        if ready:
            hits, err = clamscan(ready)
            if err:
                log.warning("clamscan error: %s", err)
            else:
                handle_hits(hits)
                for p in ready:
                    if p in cur:
                        seen[p] = cur[p][0]
                d["scanned"] = d.get("scanned", 0) + len(ready)
                log.info("filescan: %d new file(s), %d threat(s)", len(ready), len(hits))
        d["seen"] = {p: t for p, t in seen.items() if p in cur}
        d["pending"] = pending
        if now - d.get("db_updated", 0) > 86400:
            d["db_updated"] = now
            _save(STATE, d)
            r = update_db()
            log.info("freshclam: %s", r)
            d = _load(STATE, d)
            d["db_result"] = r
        _save(STATE, d)
    finally:
        _lock.release()


def register_tools() -> None:
    from .tools import confirm, mcp

    @mcp.tool()
    def scan_files(path: str = "") -> dict | str:
        """Virus-scan a file or folder with ClamAV (default: the whole Downloads folder). Infected files are
        quarantined. Use for "방금 받은 파일 안전해?", "다운로드 폴더 검사해줘". Can take a few minutes."""
        target = Path(os.path.expanduser(path)) if path else WATCH[0]
        if not target.exists():
            return f"찾을 수 없어요: {target}"
        if Path.home() not in target.resolve().parents and target.resolve() != Path.home():
            return "홈 폴더 안의 파일만 검사할 수 있어요."
        t0 = time.time()
        hits, err = clamscan([str(target)], timeout=1800)
        if err:
            return f"검사 실패: {err}"
        recs = handle_hits(hits)
        return {"scanned": str(target), "seconds": round(time.time() - t0),
                "threats": [{"name": r["name"], "threat": r["threat"], "quarantine_id": r["id"]} for r in recs],
                "result": "깨끗해요" if not recs else f"{len(recs)}개 격리함"}

    @mcp.tool()
    def quarantine_list() -> list[dict] | str:
        """List files JARVIS quarantined as malware (격리된 파일)."""
        q = _load(QLOG, [])
        return [{k: r[k] for k in ("id", "name", "at", "threat", "from")} for r in q if Path(r["stored"]).exists()] \
            or "격리된 파일이 없어요."

    @mcp.tool()
    def quarantine_action(quarantine_id: str, action: str) -> str:
        """Restore ('restore', back to where it was) or permanently delete ('delete') a quarantined file.
        Always asks the user to confirm first. Restoring malware is dangerous: warn the user."""
        q = _load(QLOG, [])
        r = next((x for x in q if x["id"] == quarantine_id and Path(x["stored"]).exists()), None)
        if not r:
            return "그 격리 파일을 찾지 못했어요."
        if action == "delete":
            def run() -> str:
                Path(r["stored"]).chmod(0o600)
                Path(r["stored"]).unlink()
                return f"{r['name']} 을(를) 완전히 지웠어요."
            return confirm.propose(f"permanently delete quarantined file {r['name']} ({r['threat']})", run)
        if action == "restore":
            def run() -> str:
                dest = Path(r["from"])
                if dest.exists():
                    dest = dest.with_name(f"restored_{dest.name}")
                shutil.move(r["stored"], dest)
                dest.chmod(0o600)
                return f"{r['name']} 을(를) {dest} 로 되돌렸어요. 악성으로 판정된 파일이라 열지 않는 게 좋아요."
            return confirm.propose(f"restore quarantined MALWARE file {r['name']} ({r['threat']}) to {r['from']}", run)
        return "action 은 restore 또는 delete 예요."
