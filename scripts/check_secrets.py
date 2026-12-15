#!/usr/bin/env python3
"""공개 저장소에 비밀이 올라가는 것을 막는 검사.

  python3 scripts/check_secrets.py --all      # 올라갈 수 있는 파일 전부
  python3 scripts/check_secrets.py --staged   # 커밋할 내용 (pre-commit)
  python3 scripts/check_secrets.py --push     # 푸시할 커밋 전부 (pre-push, 기록 속 파일까지)

1) 올리면 안 되는 경로  2) 이 컴퓨터의 실제 키·토큰·개인정보 값  3) 키처럼 생긴 글자를 찾는다.
찾은 값은 화면에 찍지 않는다. 값 목록은 로컬 파일에서 그때그때 읽고 저장하지 않는다.
"""

import json
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BAD_PATH = re.compile(
    r"(^|/)\.env(?!\.example$)|(^|/)\.?secrets[^/]*/|^backend/data|(^|/)\.cache|알아둘것|voiceprint|"
    r"\.(pem|key|p12|pfx|p8|keystore|db|sqlite3?|jsonl|log|pcap)$|(^|/)(id_rsa|id_ed25519)|"
    r"(client_secret|credentials|token)[^/]*\.json$", re.I)
PATTERNS = {
    "개인 키": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "API 키 모양": r"\b(?:sk|pk|rk)[-_][A-Za-z0-9_\-]{20,}|\bgh[pousr]_[A-Za-z0-9]{30,}|github_pat_\w{30,}|\bAKIA[0-9A-Z]{16}\b|"
                 r"\bAIza[\w\-]{35}|GOCSPX-[\w\-]{20,}|\bxox[abprs]-[\w\-]{10,}|\bya29\.[\w\-]{20,}|\bglpat-[\w\-]{20,}",
    "텔레그램 토큰": r"\b\d{8,10}:[A-Za-z0-9_\-]{35}\b",
    "키 대입": r"(?i)(?:api_?key|secret|token|password)\w*[\"']?\s*[:=]\s*[\"'][A-Za-z0-9_\-/+]{24,}[\"']",
    "휴대폰 번호": r"\b01[016789][-\s]?\d{3,4}[-\s]\d{4}\b",
    "주민등록번호": r"\b\d{6}-[1-4]\d{6}\b",
    "Tailscale 주소": r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b|\b[\w\-]+\.tail[0-9a-f]+\.ts\.net\b",
    "홈 폴더 경로": r"/Users/(?!Shared\b|\.\.\.|<)[a-z][\w.\-]+/",
}
PUBLIC_OK = {"universe_domain", "scope", "scopes", "token_uri", "auth_uri", "type", "token_type"}
BINARY = (".ico", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".woff", ".woff2")
LOCKS = ("uv.lock", "bun.lockb", "package-lock.json")


def git(*args: str) -> bytes:
    return subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=ROOT, capture_output=True, check=True).stdout


def local_values() -> dict[str, str]:
    """이 컴퓨터에만 있는 실제 값 → {이름: 값}."""
    out: dict[str, str] = {}

    def put(name: str, v) -> None:
        v = str(v).strip().strip("\"'")
        if len(v) >= 7:
            out[name] = unicodedata.normalize("NFC", v)

    def walk(o, name: str) -> None:
        if isinstance(o, dict):
            for k, v in o.items():
                if k not in PUBLIC_OK:
                    walk(v, f"{name}.{k}")
        elif isinstance(o, list):
            for v in o:
                walk(v, name)
        elif isinstance(o, str) and len(o) >= 12 and not o.startswith("http"):
            put(name, o)

    for env in [*ROOT.glob("backend/.env*"), *ROOT.glob("frontend/.env*")]:
        if env.name.endswith(".example"):
            continue
        for line in env.read_text(errors="replace").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                if re.search(r"KEY|SECRET|TOKEN|ID|PASS|PHONE|NUMBER|USER|IP|HOST", k.strip(), re.I):
                    put(k.strip(), v.split(" #")[0])
                    if digits := re.fullmatch(r"\+?[\d\-\s]{9,15}", v.strip()):
                        put(k.strip(), re.sub(r"\D", "", digits.group(0)))
    for d in ROOT.glob("backend/secrets*"):
        for f in d.iterdir():
            if f.is_file():
                t = f.read_text(errors="replace")
                try:
                    walk(json.loads(t), f.name)
                except ValueError:
                    put(f.name, t)
    personal = {"android": ("serial", "serial_no", "addr"), "presence": ("phone_ip", "phone_mac"), "telegram": ("owner_id", "session")}
    for name, keys in personal.items():
        try:
            o = json.loads((ROOT / f"backend/data/{name}.json").read_text())
            for k in keys:
                if o.get(k):
                    put(f"{name}.{k}", o[k])
                    if ":" in str(o[k]) and str(o[k]).count(":") == 1:
                        put(f"{name}.{k}", str(o[k]).split(":")[0])
        except Exception:
            pass
    try:
        c = json.loads((ROOT / "backend/data/commute.json").read_text())
        for place in ("home", "work"):
            for k in ("address", "name", "x", "y"):
                if c.get(place, {}).get(k):
                    put(f"commute.{place}.{k}", c[place][k])
            if m := re.search(r"\S+(로|길)\s?\d+", c.get(place, {}).get("address", "")):
                out[f"commute.{place}.street"] = m.group(0)
    except Exception:
        pass
    return out


def scan(path: str, data: bytes, values: dict[str, str]) -> list[str]:
    path = unicodedata.normalize("NFC", path)
    if BAD_PATH.search(path):
        return [f"{path}: 올리면 안 되는 파일"]
    if path.lower().endswith(BINARY):
        return []
    text = unicodedata.normalize("NFC", data.decode("utf-8", "replace"))
    found = []
    for name, v in values.items():
        i = text.find(v)
        if i >= 0:
            found.append(f"{path}:{text.count(chr(10), 0, i) + 1}: 실제 값 ({name})")
    if not path.endswith(LOCKS):
        for n, line in enumerate(text.splitlines(), 1):
            if "check-secrets: ok" in line:
                continue
            found += [f"{path}:{n}: {label}" for label, rx in PATTERNS.items() if re.search(rx, line)]
    return found


def targets(mode: str):
    if mode == "--all":
        for p in git("ls-files", "-z", "--cached", "--others", "--exclude-standard").decode().split("\0"):
            f = ROOT / p
            if p and f.is_file():
                yield p, f.read_bytes()
    elif mode == "--staged":
        for p in git("diff", "--cached", "--name-only", "-z", "--diff-filter=ACMR").decode().split("\0"):
            if p:
                yield p, git("show", f":{p}")
    else:  # --push: 아직 원격에 없는 커밋이 건드린 모든 파일
        for commit in git("rev-list", "--all", "--not", "--remotes").decode().split():
            for p in git("diff-tree", "--root", "-r", "--no-commit-id", "--name-only", "-z", "--diff-filter=ACMR", commit).decode().split("\0"):
                if p:
                    yield p, git("show", f"{commit}:{p}")


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "--all"
    if mode not in ("--all", "--staged", "--push"):
        print(__doc__)
        return 2
    values = local_values()
    n, problems = 0, []
    for path, data in targets(mode):
        n += 1
        problems += scan(path, data, values)
    if problems:
        print("⛔ 비밀이나 개인정보로 보이는 것이 있어 멈췄습니다:")
        for p in sorted(set(problems)):
            print("  -", p)
        return 1
    print(f"✓ 비밀 검사 통과 (파일 {n}개, 실제 값 {len(values)}개와 대조)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
