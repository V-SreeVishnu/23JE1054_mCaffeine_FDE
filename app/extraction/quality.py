"""Decide whether extracted text is real, readable text.

The brief warns that some "digital" PDFs have a garbled text layer
(sample 4: the page is a JPEG and the hidden text layer is Latin-1 symbol
soup like "×¸÷ ¿«°×¦¶"). Counting characters isn't enough: sample 4 has 374
characters of text. So we ask three questions about the text itself:

1. Is there enough of it?          (a scan has ~0 characters)
2. Are the characters plausible?   (letters, digits, normal punctuation, ₹)
3. Does it read like words, and does it mention things a PO always has
   ("order", "total", "qty", "date", ...)?

Only text that passes all three is parsed. Anything else is reported as
"can't be read automatically" (or sent to OCR, when enabled), so the
review form is never filled with garbage.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

MIN_CHARS = 40
MIN_PLAUSIBLE_CHAR_RATIO = 0.90
MIN_WORDLIKE_RATIO = 0.60
MIN_ANCHORS = 2

# Characters a normal English/Indian business document is made of.
_PLAUSIBLE = re.compile(r"[A-Za-z0-9\s.,:;\-/#&()%'\"₹@+*_|\[\]–—‘’“”•°×]")
_ANCHORS = {
    "purchase": r"purchase",
    "order": r"\border\b",
    "po": r"\bp\.?\s?o\b",
    "total": r"total",
    "qty": r"\bqty\b|quantity",
    "date": r"\bdate\b",
    "price": r"price|rate",
    "amount": r"amount",
    "vendor": r"vendor|supplier",
}


@dataclass
class Quality:
    readable: bool
    reason: str               # machine-readable: ok | no_text | garbled | not_a_po
    detail: str               # human-readable, for logs and the README
    chars: int
    plausible_ratio: float
    wordlike_ratio: float
    anchors: list[str]


def _wordlike(token: str) -> bool:
    """'Industries', 'SKU', 'PO-2026-001', '₹1,200' pass; '¿«°×¦¶', 'xqzv' fail."""
    if re.search(r"\d", token):
        return bool(re.fullmatch(r"[A-Za-z₹.#/:\-]*[\d,.\-/:]+[A-Za-z%.]*", token)) or bool(
            re.fullmatch(r"[A-Z]{1,6}-?\d[\w\-/]*", token)
        )
    letters = re.sub(r"[^A-Za-z]", "", token)
    if len(letters) < len(token.strip(".,:;()'\"")) or not letters:
        return False
    if len(letters) <= 3:
        return True
    return bool(re.search(r"[aeiouyAEIOUY]", letters))


def assess(text: str) -> Quality:
    stripped = re.sub(r"\s+", "", text)
    n = len(stripped)
    if n < MIN_CHARS:
        return Quality(False, "no_text", f"only {n} characters of text (looks like a scan)", n, 0.0, 0.0, [])

    plausible = sum(1 for c in stripped if _PLAUSIBLE.match(c)) / n
    # pdfplumber writes "(cid:123)" for glyphs it can't map to Unicode.
    cid = len(re.findall(r"\(cid:\d+\)", text))
    if cid:
        plausible = min(plausible, 1 - cid * 8 / n)

    tokens = [t for t in text.split() if len(t) >= 2]
    wordlike = sum(_wordlike(t) for t in tokens) / max(len(tokens), 1)
    lowered = text.lower()
    anchors = [k for k, rx in _ANCHORS.items() if re.search(rx, lowered)]

    metrics = (n, round(plausible, 3), round(wordlike, 3), anchors)
    if plausible < MIN_PLAUSIBLE_CHAR_RATIO or wordlike < MIN_WORDLIKE_RATIO:
        return Quality(
            False, "garbled",
            f"text layer looks garbled ({plausible:.0%} normal characters, {wordlike:.0%} word-like tokens)",
            *metrics,
        )
    if len(anchors) < MIN_ANCHORS:
        return Quality(False, "not_a_po", "text is readable but has none of the usual PO labels", *metrics)
    return Quality(True, "ok", "readable text layer", *metrics)
