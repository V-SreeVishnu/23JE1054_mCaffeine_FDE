"""Where text comes from: the PDF's text layer, or OCR of the page image.

Both return lines of `Phrase` boxes, so the parser is shared.
"""
from __future__ import annotations

import logging
import os
from functools import lru_cache

import pdfplumber

from .layout import Line, Phrase, group_lines, merge_words

log = logging.getLogger(__name__)

MAX_PAGES = 10  # a PO is 1-3 pages; refuse to burn CPU on a 500-page upload


def text_layer_lines(pdf: pdfplumber.PDF) -> tuple[list[Line], str]:
    """Words from the text layer, grouped into lines and phrases.

    Pages are stacked vertically (page 2 starts below page 1) so a table
    that continues on the next page stays in reading order.
    """
    lines: list[Line] = []
    texts: list[str] = []
    offset = 0.0
    for page in pdf.pages[:MAX_PAGES]:
        words = page.extract_words(keep_blank_chars=False, use_text_flow=False)
        boxes = [
            Phrase(w["text"], w["x0"], w["x1"], w["top"] + offset, w["bottom"] + offset)
            for w in words
        ]
        lines += [merge_words(ln) for ln in group_lines(boxes)]
        texts.append(page.extract_text() or "")
        offset += float(page.height)
    return lines, "\n".join(texts)


# --------------------------------------------------------------------------- #
# OCR (optional)
# --------------------------------------------------------------------------- #

def ocr_enabled() -> bool:
    return os.getenv("OCR_ENABLED", "true").strip().lower() in {"1", "true", "yes", "on"}


@lru_cache(maxsize=1)
def _engine():
    # Imported lazily: the model loads in ~1 s and needs ~250 MB of RAM, so we
    # only pay for it the first time a PDF actually needs OCR.
    from rapidocr_onnxruntime import RapidOCR

    return RapidOCR(intra_op_num_threads=1, inter_op_num_threads=1)


OCR_DPI = int(os.getenv("OCR_DPI", "100"))


def ocr_lines(pdf: pdfplumber.PDF) -> tuple[list[Line], str, float]:
    """Render each page to an image and OCR it.

    Returns (lines, plain text, mean confidence 0-1). Raises ImportError if
    the OCR package isn't installed; the caller treats that as "OCR off".
    """
    import numpy as np

    engine = _engine()
    lines: list[Line] = []
    texts: list[str] = []
    confs: list[float] = []
    offset = 0.0
    for page in pdf.pages[:MAX_PAGES]:
        img = page.to_image(resolution=OCR_DPI).original.convert("RGB")
        result, _ = engine(np.array(img))
        boxes = []
        for quad, text, conf in result or []:
            xs = [pt[0] for pt in quad]
            ys = [pt[1] for pt in quad]
            boxes.append(Phrase(text.strip(), min(xs), max(xs), min(ys) + offset, max(ys) + offset, float(conf)))
            confs.append(float(conf))
        page_lines = group_lines([b for b in boxes if b.text])
        lines += page_lines
        texts.append("\n".join(ln.text for ln in page_lines))
        offset += img.height
    mean_conf = sum(confs) / len(confs) if confs else 0.0
    return lines, "\n".join(texts), mean_conf
