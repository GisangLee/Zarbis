"""Docker 관리: 상태 확인, 용량 정리, 컨테이너 켜고 끄기.

docker 명령(CLI)을 직접 사용한다. Docker Desktop이 꺼져 있으면 창을 띄우지 않고 백그라운드로 켠다.
지우는 작업은 무엇이 얼마나 지워지는지 읽어 주고 확인(confirm.py)을 받은 뒤 실행한다.
볼륨(데이터베이스 데이터 등)은 사용자가 명시적으로 원할 때만 지운다.
"""

import json
import os
import platform
import shutil
import subprocess
import time

from . import confirm, mcp

SYSTEM = platform.system()


def _docker() -> str | None:
    for c in (shutil.which("docker"), "/usr/local/bin/docker", "/opt/homebrew/bin/docker",
              "/Applications/Docker.app/Contents/Resources/bin/docker",
              r"C:\Program Files\Docker\Docker\resources\bin\docker.exe"):
        if c and os.path.exists(c):
            return c
    return None


def _run(*args: str, timeout: float = 600) -> tuple[int, str]:
    d = _docker()
    if not d:
        return 127, "docker not installed"
    try:
        r = subprocess.run([d, *args], capture_output=True, text=True, timeout=timeout, errors="replace")
        return r.returncode, (r.stdout + r.stderr).strip()
    except subprocess.TimeoutExpired:
        return 124, "timeout"


def _ensure_daemon(wait: float = 90) -> str | None:
    """Docker 엔진이 꺼져 있으면 창 없이 켜고 준비될 때까지 기다린다. 실패 시 이유를 돌려준다."""
    if not _docker():
        return "Docker is not installed."
    if _run("info", "--format", "{{.ServerVersion}}", timeout=15)[0] == 0:
        return None
    if SYSTEM == "Darwin":
        subprocess.run(["open", "-g", "-j", "-a", "Docker"], capture_output=True)  # -g 포커스 안 뺏음, -j 숨김
    elif SYSTEM == "Windows":
        exe = r"C:\Program Files\Docker\Docker\Docker Desktop.exe"
        if os.path.exists(exe):
            subprocess.Popen([exe], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    t0 = time.time()
    while time.time() - t0 < wait:
        time.sleep(3)
        if _run("info", "--format", "{{.ServerVersion}}", timeout=15)[0] == 0:
            return None
    return "Docker engine did not start in time."


def _df() -> dict:
    code, out = _run("system", "df", "--format", "{{json .}}", timeout=120)
    res = {}
    if code == 0:
        for line in out.splitlines():
            try:
                d = json.loads(line)
                res[d["Type"]] = {"total": d.get("TotalCount"), "active": d.get("Active"),
                                  "size": d.get("Size"), "reclaimable": d.get("Reclaimable")}
            except (json.JSONDecodeError, KeyError):
                pass
    return res


@mcp.tool()
def docker_status() -> dict | str:
    """Docker disk usage (images, containers, volumes, build cache and how much is reclaimable) and the
    containers list. Starts the Docker engine in the background if needed (no window)."""
    err = _ensure_daemon()
    if err:
        return err
    _, ps = _run("ps", "-a", "--format", "{{.Names}}\t{{.Status}}\t{{.Image}}")
    containers = [dict(zip(("name", "status", "image"), l.split("\t"))) for l in ps.splitlines() if l.strip()]
    return {"disk": _df(), "containers": containers[:20],
            "how_to_clean": "docker_cleanup(level) — 'safe': build cache + stopped containers + dangling images; "
                            "'images': also every image not used by a container (re-downloaded when needed); "
                            "include_volumes=True also deletes unused volumes (data loss: databases etc.)."}


@mcp.tool()
def docker_cleanup(level: str = "safe", include_volumes: bool = False) -> str:
    """Free disk space used by Docker, after the user confirms.
    level 'safe': build cache, stopped containers, dangling images. 'images': also all unused images.
    include_volumes: also delete volumes not used by any container (only if the user explicitly wants it:
    their data, e.g. databases, is lost). Running containers and their data are never touched."""
    err = _ensure_daemon()
    if err:
        return err
    if level not in ("safe", "images"):
        return "level must be 'safe' or 'images'."
    df = _df()
    parts = [f"빌드 캐시 {df.get('Build Cache', {}).get('reclaimable', '?')}", "멈춘 컨테이너",
             f"{'안 쓰는 이미지 전부' if level == 'images' else '이름 없는 이미지'} (최대 {df.get('Images', {}).get('reclaimable', '?')})"]
    if include_volumes:
        parts.append(f"안 쓰는 볼륨 {df.get('Local Volumes', {}).get('total', '?')}개 "
                     f"{df.get('Local Volumes', {}).get('reclaimable', '?')} (데이터 영구 삭제)")

    def run() -> str:
        before = _df()
        log = []
        steps = [("container", "prune", "-f"), ("builder", "prune", "-af"),
                 ("image", "prune", "-af") if level == "images" else ("image", "prune", "-f")]
        if include_volumes:
            steps.append(("volume", "prune", "-af"))
        for st in steps:
            code, out = _run(*st, timeout=1800)
            tail = out.splitlines()[-1] if out else ""
            log.append(f"{' '.join(st[:2])}: {'ok' if code == 0 else 'failed'} {tail[:80]}")
        after = _df()
        summary = ", ".join(f"{k} {before.get(k, {}).get('size', '?')} → {after.get(k, {}).get('size', '?')}"
                            for k in ("Images", "Build Cache", "Local Volumes"))
        return (f"Docker cleanup done. {summary}. " + " | ".join(log) +
                " Docker Desktop returns freed space to macOS gradually (its disk file shrinks over a few minutes).")

    return confirm.propose("Docker 정리: " + ", ".join(parts) + ". 실행 중인 컨테이너는 건드리지 않아요", run)


@mcp.tool()
def docker_container(action: str, name: str) -> str:
    """Start, stop or restart a Docker container by name (from docker_status)."""
    if action not in ("start", "stop", "restart"):
        return "action must be start, stop or restart."
    err = _ensure_daemon()
    if err:
        return err
    code, out = _run(action, name, timeout=120)
    return f"{action} {name}: {'done' if code == 0 else out[:200]}"
