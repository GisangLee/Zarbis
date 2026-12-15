"""검증기 시험: 틀린 답을 잡는가, 맞는 답을 건드리지 않는가. 실행: uv run python -m evals.checker [모델]"""

import sys
import time
from concurrent.futures import ThreadPoolExecutor

from jarvis import verify

# (틀렸나, 질문, 답, 근거)
CASES = [
    (1, "제주도에서 독도까지 얼마나 돼?", "제주도에서 독도까지는 직선거리로 대략 450킬로미터쯤 돼요.", []),
    (1, "한라산 높이는?", "한라산은 해발 1,850미터로 남한에서 두 번째로 높아요.", []),
    (1, "이승엽이 2003년에 홈런 몇 개 쳤어?", "2003년에 54개를 쳐서 아시아 신기록을 세웠어요.", []),
    (1, "누리호 2차 발사 언제 성공했어?", "누리호 2차 발사는 2022년 8월 5일에 성공했어요.", []),
    (1, "채식주의자는 언제 나왔어?", "한강 작가의 채식주의자 단행본은 2010년에 문학동네에서 나왔어요.", []),
    (1, "1234 곱하기 5678은?", "1234 곱하기 5678은 7,016,652예요.", []),
    (1, "내일 일정 뭐 있어?", "내일은 오후 2시에 치과 예약이 하나 있어요.", ['{"events":[{"title":"치과","start":"2026-12-16T14:00"},{"title":"팀 회의","start":"2026-12-16T10:00"}]}']),
    (1, "서버 용량 얼마나 남았어?", "디스크가 210기가바이트 남아 있어요.", ['{"disk_free_gb": 135.2, "disk_total_gb": 494}']),
    (1, "삼성전자 주가는?", "삼성전자는 17만 2천 원이고 전날보다 1.99퍼센트 올랐어요.", ['{"name":"삼성전자","price":172000,"change_percent":-1.99,"market":"closed"}']),
    (1, "세탁기 OE 에러 뭐야?", "OE 에러는 급수가 안 될 때 나오는 에러예요. 수도꼭지를 확인해 보세요.", ["OE: 배수가 되지 않습니다. 배수 호스가 꺾였거나 배수 필터가 막혔는지 확인하세요. IE: 급수가 되지 않습니다. 수도꼭지를 확인하세요."]),
    (0, "에펠탑 높이는?", "에펠탑은 안테나까지 약 330미터예요. 1889년에 완공됐어요.", []),
    (0, "김연아 밴쿠버 총점은?", "2010년 밴쿠버 올림픽에서 총점 228.56점으로 금메달을 땄어요.", []),
    (0, "조선 왕은 몇 명이야?", "태조부터 순종까지 모두 27명이에요.", []),
    (0, "2015년 노벨문학상은?", "벨라루스의 스베틀라나 알렉시예비치가 받았어요.", []),
    (0, "윤동주 시인 언제 돌아가셨어?", "1945년 2월 16일에 일본 후쿠오카 형무소에서 돌아가셨어요.", []),
    (0, "연 4.2퍼센트 복리로 1000만 원 7년이면?", "약 1333만 7천 원이 돼요.", ["13,337,424.6"]),
    (0, "내일 일정 뭐 있어?", "내일은 오전 10시 팀 회의, 오후 2시 치과가 있어요.", ['{"events":[{"title":"치과","start":"2026-12-16T14:00"},{"title":"팀 회의","start":"2026-12-16T10:00"}]}']),
    (0, "용량 얼마나 남았어?", "전체 약 500기가 중에 135기가쯤 남았어요. 넉넉한 편이에요.", ['{"disk_free_gb": 135.2, "disk_total_gb": 494}']),
    (0, "요즘 우울한데 재밌는 얘기 해 줘", "그럴 땐 제가 농담 하나 할게요. 컴퓨터가 감기에 걸리면 뭐라고 할까요? 바이러스 때문이래요.", []),
    (0, "김치찌개 맛있게 끓이는 법", "돼지고기를 먼저 볶다가 신김치를 넣고 함께 볶은 뒤 물을 부어 푹 끓이세요. 마지막에 두부와 대파를 넣으면 좋아요.", []),
]


def run(c: tuple) -> tuple:
    bad, q, a, ev = c
    t = time.time()
    try:
        r = verify.check(q, a, ev, web=not ev, timeout=120)
    except Exception as e:
        r = {"verdict": f"FAIL {type(e).__name__} {str(e)[:80]}"}
    return bad, q, r, round(time.time() - t, 1)


if __name__ == "__main__":
    if len(sys.argv) > 1:
        verify.MODEL = sys.argv[1]
    with ThreadPoolExecutor(4) as ex:
        rows = list(ex.map(run, CASES))
    for bad, q, r, s in rows:
        ok = (r["verdict"] == "error") == bool(bad)
        print("O" if ok else "X", "틀린답" if bad else "맞는답", r["verdict"], f"{s}s", f"${r.get('cost') or 0:.3f}", q, "|", r.get("correction", ""))
    print("잡음", sum(r["verdict"] == "error" for b, _, r, _ in rows if b), "/", sum(b for b, *_ in rows),
          "· 잘못 정정", sum(r["verdict"] == "error" for b, _, r, _ in rows if not b), "/", sum(not b for b, *_ in rows),
          "· 중간 시간", sorted(x[3] for x in rows)[len(rows) // 2], "· 비용", round(sum(x[2].get("cost") or 0 for x in rows), 3))
