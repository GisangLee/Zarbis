"""스캔본 PDF 의 글자 읽기: macOS 에 들어 있는 글자 인식(Vision)을 쓴다. 무료이고 Mac 밖으로 나가지 않는다. 다른 OS 에서는 쓰지 않는다."""

from __future__ import annotations

import sys

MAX_PAGES = 400


def available() -> bool:
    if sys.platform != "darwin":
        return False
    try:
        import Vision  # noqa: F401
        return True
    except ImportError:
        return False


def image_text(png: bytes) -> str:
    """그림 한 장의 글자 (위에서 아래 순서). 확신이 낮은 줄은 버린다."""
    import objc
    import Vision
    from Foundation import NSData
    with objc.autorelease_pool():
        req = Vision.VNRecognizeTextRequest.alloc().init()
        req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        req.setRecognitionLanguages_(["ko-KR", "en-US"])
        req.setUsesLanguageCorrection_(True)
        h = Vision.VNImageRequestHandler.alloc().initWithData_options_(NSData.dataWithBytes_length_(png, len(png)), None)
        ok, err = h.performRequests_error_([req], None)
        if not ok:
            raise RuntimeError(f"글자 인식 실패: {str(err)[:100]}")
        out = []
        for r in req.results() or []:
            t = r.topCandidates_(1)
            if t and t[0].confidence() >= 0.3:
                out.append(str(t[0].string()))
        return "\n".join(out)


def pdf_text(path: str, wait=lambda: None) -> list[tuple[str, str]]:
    """[(쪽, 글)]. wait 는 한 쪽마다 불러, 쉬어야 할 때 기다리게 한다."""
    import pymupdf
    out = []
    with pymupdf.open(path) as doc:
        for i in range(min(len(doc), MAX_PAGES)):
            wait()
            page = doc[i]
            zoom = min(2.5, 2600 / max(page.rect.width, page.rect.height, 1))
            t = image_text(page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False).tobytes("png"))
            if t.strip():
                out.append((f"{i + 1}쪽", t))
    return out
