"""문서 검색 시험: 내 문서에서 무작위 문단을 골라 로컬 AI 로 질문을 만들고, 그 문단을 다시 찾는지 센다.

실행: uv run python -m evals.docs [문제 수]     (Claude 를 쓰지 않음. 문제는 data/evals/docs.json 에만 저장되고 내용은 출력하지 않는다)
문제 파일을 지우면 새로 만든다.
"""

import json
import os
import random
import re
import sys
import time

from jarvis import brain, docindex
from jarvis.config import DATA_DIR
from jarvis.local_llm import extract

F = DATA_DIR / "evals" / "docs.json"
MAKE = ("아래 글을 예전에 읽은 사람이 나중에 다시 찾으려고 비서에게 물어볼 만한 질문을 하나 만들어. 글이 영어여도 질문은 한국어로, 무엇에 대한 것인지 드러나게, "
        "글의 문장을 베끼지 말고. 글이 목차·표·깨진 글자라 어려우면 좋은질문을 false 로.")


def squash(t: str) -> str:
    return re.sub(r"\s+", "", t)


def make(n: int) -> list[dict]:
    c = docindex.connect()
    files = [r[0] for r in c.execute("select distinct c.file_id from vecs v join chunks c on c.id=v.chunk_id")]
    out: list[dict] = []
    while len(out) < n:
        brain.PAUSE.touch()
        text, path = c.execute("select c.text, f.path from vecs v join chunks c on c.id=v.chunk_id join files f on f.id=c.file_id where c.file_id=? order by random() limit 1",
                               (random.choice(files),)).fetchone()
        if len(text) < 250:
            continue
        x = extract(f"파일 이름: {os.path.basename(path)}\n{MAKE}", text[:1500], {"질문": "문장", "좋은질문": True})
        q = x.get("질문")
        if not isinstance(q, str) or len(q) < 10 or x.get("좋은질문") is not True:
            continue
        en = extract("Translate this Korean question into a short English search query with the standard technical terms.", q, {"english": "query"}).get("english")
        out.append({"q": q, "en": en if isinstance(en, str) else "", "file": os.path.basename(docindex._short(path)), "key": squash(text)[:100]})
    F.parent.mkdir(exist_ok=True)
    F.write_text(json.dumps(out, ensure_ascii=False))
    F.chmod(0o600)
    return out


def main() -> None:
    qs = json.loads(F.read_text()) if F.exists() else make(int(sys.argv[1]) if len(sys.argv) > 1 else 60)
    for name, en in (("한국어만", False), ("영어도 함께", True)):
        p, f, t = [], [], []
        for x in qs:
            s = time.time()
            got = docindex.search(x["q"], limit=25, english=x["en"] if en else "")
            t.append(time.time() - s)
            p.append(next((i for i, r in enumerate(got, 1) if x["key"] in squash(r["text"])), 999))
            f.append(next((i for i, r in enumerate(got, 1) if r["file"] == x["file"]), 999))
        print(name, f"{len(qs)}문제 · 문단", *(f"상위{k}: {sum(r <= k for r in p)}" for k in (3, 10, 25)), "· 파일", *(f"상위{k}: {sum(r <= k for r in f)}" for k in (3, 10, 25)),
              f"· {sorted(t)[len(t) // 2]:.2f}초")


if __name__ == "__main__":
    main()
