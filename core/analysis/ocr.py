from __future__ import annotations
'''Optional on-screen-text detection with rapidocr (CPU, ONNX). Absent -> reported as unavailable, never faked.'''
from pathlib import Path
from typing import Any

_engine: Any = None


def available() -> bool:
    try:
        import rapidocr_onnxruntime  # type: ignore  # noqa: F401
        return True
    except ImportError:
        return False


def read_text(image_path: str | Path) -> dict[str, Any]:
    '''Returns {"available": bool, "items": [{"text","bbox_norm":[x0,y0,x1,y1],"position","confidence"}]}.'''
    global _engine
    if not available():
        return {"available": False, "items": [], "reason": "rapidocr-onnxruntime is not installed (optional extra 'ocr')."}
    from PIL import Image
    import numpy as np  # rapidocr depends on numpy
    if _engine is None:
        from rapidocr_onnxruntime import RapidOCR  # type: ignore
        _engine = RapidOCR()
    with Image.open(image_path) as im:
        rgb = im.convert("RGB")
        w, h = rgb.size
        result, _ = _engine(np.array(rgb))
    items = []
    for box, text, conf in result or []:
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        x0, y0, x1, y1 = min(xs) / w, min(ys) / h, max(xs) / w, max(ys) / h
        cy = (y0 + y1) / 2
        items.append({"text": str(text), "bbox_norm": [round(x0, 3), round(y0, 3), round(x1, 3), round(y1, 3)],
                      "position": "top" if cy < 0.33 else ("middle" if cy < 0.66 else "bottom"), "confidence": round(float(conf), 3)})
    return {"available": True, "items": items}
