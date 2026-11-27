"""Find PO fields in positioned lines of text. Template-agnostic.

We don't hard-code where things sit on the page. Instead:

* Header fields (PO number, date, vendor, total) are found by LABEL. A label
  is matched by a regex at the start of a phrase ("PO Number", "P.O. #",
  "Order No.", "Purchase Order No."). The value is looked for in three places,
  in order: after the label in the same phrase ("PO Number : PO-2026-001"),
  in the next phrase to the right on the same line, or directly BELOW the
  label (the boxed grid in sample 4). Each candidate must pass a check for
  that field (a PO number has a digit, a date parses, a total is money), so
  "Order Date" is never mistaken for a PO number.

* Line items come from the table. We find the header row (a line with Qty,
  Price/Rate and Amount columns), use the x-position of each header word to
  draw column boundaries, then drop every phrase below into the column its
  centre falls in. Unknown columns (like "Sr.") are just ignored. A line that
  only has description text, right under an item, is a wrapped description
  and is joined to the item above (MC-027 in sample 1).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Callable

from ..validation import ParseError, normalize_po_number, parse_date, parse_money, parse_quantity
from .layout import Line, Phrase

_SEP = r"\s*[:\-–]?\s*"

PO_NUMBER_LABEL = re.compile(
    r"^(?:purchase\s*order|p\.?\s*o\.?|order)\s*(?:no\.?|number|num\.?|#|ref\.?)" + _SEP, re.I
)
DATE_LABEL = re.compile(r"^(?:purchase\s*order\s*|p\.?\s*o\.?\s*|order\s*)?date\b" + _SEP, re.I)
VENDOR_LABEL = re.compile(r"^(?:vendor|supplier|seller)(?:\s*name)?(?:\s*details)?\b" + _SEP, re.I)
TOTAL_LABELS = [  # most specific first; plain "Total" only as a last resort
    re.compile(
        r"^(?:p\.?\s*o\.?\s*total|grand\s*total|total\s*po\s*value|total\s*amount|net\s*(?:total|amount)"
        r"|total\s*value|order\s*total)\s*(?:\([^)]*\))?" + _SEP, re.I
    ),
    re.compile(r"^total(?!\s*(?:qty|quantity|items?|units?))\s*(?:\([^)]*\))?" + _SEP, re.I),
]
# Labels that are NOT values; used so "Order Date" isn't read as a vendor, etc.
OTHER_LABELS = re.compile(
    r"^(?:deliver(?:y)?\s*(?:to|address|date)?|ship\s*to|bill\s*to|currency|payment|gstin|pan|"
    r"terms|notes?|buyer|consignee|invoice\s*to|address)\b", re.I
)

COLUMN_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("sku", re.compile(r"sku|item\s*code|product\s*code|^code$|item\s*no|part\s*no|article", re.I)),
    ("quantity", re.compile(r"^qty|quantity", re.I)),
    ("unit_price", re.compile(r"unit\s*price|^rate|^price|unit\s*cost|^cost", re.I)),
    ("line_total", re.compile(r"amount|line\s*total|^total|^value|net\s*value", re.I)),
    ("description", re.compile(r"desc|particulars|item\s*name|product\s*name|^items?$|^product$", re.I)),
]

_OCR_DIGITS = str.maketrans({"O": "0", "o": "0", "D": "0", "I": "1", "l": "1", "|": "1", "S": "5", "B": "8"})


@dataclass
class ParsedItem:
    sku: str
    description: str
    quantity: Decimal | None
    unit_price_paise: int | None
    line_total_paise: int | None
    raw: dict = field(default_factory=dict)


@dataclass
class ParsedPO:
    po_number: str | None = None
    po_date: str | None = None
    po_date_raw: str | None = None
    vendor_name: str | None = None
    document_total_paise: int | None = None
    line_items: list[ParsedItem] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    table_found: bool = False

    @property
    def found_anything(self) -> bool:
        return bool(self.po_number or self.document_total_paise or self.line_items)


# --------------------------------------------------------------------------- #
# Value checkers: return a clean value, or None if the candidate is wrong
# --------------------------------------------------------------------------- #

def _numeric(text: str, ocr: bool) -> str:
    """OCR often reads 0 as O and 1 as l. Fix that, but only in number cells."""
    if not ocr or not re.search(r"\d", text):
        return text
    head = re.match(r"^\s*(₹|rs\.?|inr)\s*", text, re.I)
    prefix = head.group(0) if head else ""
    return prefix + text[len(prefix):].translate(_OCR_DIGITS)


def _as_po_number(text: str) -> str | None:
    token = text.strip(" :#-").split()[0] if text.strip(" :#-") else ""
    token = token.rstrip(".,;")
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9\-/._]{2,40}", token) and re.search(r"\d", token):
        return normalize_po_number(token)
    return None


_DATE_IN_TEXT = re.compile(
    r"\d{1,2}\s*[-/.]\s*\d{1,2}\s*[-/.]\s*\d{2,4}|\d{1,2}(?:st|nd|rd|th)?[\s\-]+[A-Za-z]{3,9}\.?[\s\-,]+\d{2,4}"
    r"|\d{4}-\d{2}-\d{2}"
)


def _as_date(text: str) -> tuple[str, str] | None:
    m = _DATE_IN_TEXT.search(text)
    if not m:
        return None
    try:
        iso = parse_date(m.group(0))
    except ParseError:
        return None
    return (iso, m.group(0)) if iso else None


def _as_vendor(text: str) -> str | None:
    t = re.sub(r"\s+", " ", text).strip(" :,-")
    if not t or not re.search(r"[A-Za-z]{2}", t) or OTHER_LABELS.match(t) or _any_label(t):
        return None
    return t


def _as_money(text: str, ocr: bool = False) -> int | None:
    m = re.search(r"(?:₹|rs\.?|inr)?\s*[\dOolISB][\d,OolISB]*(?:\.\d{1,2})?", text, re.I) if ocr else None
    candidate = _numeric(m.group(0) if m else text, ocr)
    try:
        v = parse_money(candidate.strip())
    except ParseError:
        return None
    return v if v and v > 0 else None


def _any_label(text: str) -> bool:
    return any(rx.match(text) for rx in (PO_NUMBER_LABEL, DATE_LABEL, VENDOR_LABEL, *TOTAL_LABELS))


# --------------------------------------------------------------------------- #
# Label -> value search
# --------------------------------------------------------------------------- #

def _candidates(lines: list[Line], li: int, pi: int, rest: str):
    """Yield possible values for the label at lines[li].phrases[pi]."""
    label = lines[li].phrases[pi]
    if rest:
        yield rest
    # Next phrase to the right on the same line, skipping a lone ":".
    for p in lines[li].phrases[pi + 1:]:
        if p.text.strip() in {":", "-", "#"}:
            continue
        if p.x0 - label.x1 < 20 * label.height and not _any_label(p.text) and not OTHER_LABELS.match(p.text):
            yield p.text.lstrip(":- ")
        break
    # Directly below: first phrase on the next few lines that overlaps the label horizontally.
    for ln in lines[li + 1: li + 4]:
        if ln.top - label.bottom > 3.5 * label.height:
            break
        for p in ln.phrases:
            if p.x0 <= label.x1 + label.height and p.x1 >= label.x0 - label.height:
                yield p.text
                break


def _find(lines: list[Line], label_rx: re.Pattern, check: Callable[[str], object], start: int = 0):
    for li in range(start, len(lines)):
        for pi, p in enumerate(lines[li].phrases):
            m = label_rx.match(p.text)
            if not m:
                continue
            for cand in _candidates(lines, li, pi, p.text[m.end():].strip()):
                value = check(cand)
                if value:
                    return value, li
    return None, None


# --------------------------------------------------------------------------- #
# Table
# --------------------------------------------------------------------------- #

def _classify(text: str) -> str:
    t = re.sub(r"\s+", " ", text).strip()
    for name, rx in COLUMN_PATTERNS:
        if rx.search(t):
            return name
    return "other"


def _header_columns(line: Line) -> list[tuple[str, Phrase]] | None:
    cols = [(_classify(p.text), p) for p in line.phrases]
    kinds = {k for k, _ in cols}
    if {"quantity", "line_total"} <= kinds and len(kinds - {"other"}) >= 3:
        return cols
    return None


def _assign(line: Line, cols: list[tuple[str, Phrase]]) -> dict[str, str]:
    """Put each phrase in the column whose boundaries contain its centre."""
    bounds = []
    for i, (name, p) in enumerate(cols):
        left = -1e9 if i == 0 else (cols[i - 1][1].x1 + p.x0) / 2
        right = 1e9 if i == len(cols) - 1 else (p.x1 + cols[i + 1][1].x0) / 2
        bounds.append((name, left, right))
    cells: dict[str, list[str]] = {}
    for p in line.phrases:
        for name, left, right in bounds:
            if left <= p.cx < right:
                cells.setdefault(name, []).append(p.text)
                break
    return {k: " ".join(v) for k, v in cells.items()}


def _is_total_line(line: Line) -> bool:
    return any(rx.match(p.text) for p in line.phrases for rx in TOTAL_LABELS)


def _parse_table(lines: list[Line], ocr: bool) -> tuple[list[ParsedItem], int | None, bool]:
    """Return (items, index of the line after the table, header found?)."""
    for hi, line in enumerate(lines):
        cols = _header_columns(line)
        if cols:
            break
    else:
        return [], None, False

    items: list[ParsedItem] = []
    prev: Line = lines[hi]
    end = len(lines)
    for li in range(hi + 1, len(lines)):
        line = lines[li]
        if _is_total_line(line):
            end = li
            break
        if _header_columns(line):  # header repeated on a new page
            prev = line
            continue
        cells = _assign(line, cols)
        qty = amount = None
        try:
            qty = parse_quantity(_numeric(cells.get("quantity", ""), ocr)) if cells.get("quantity") else None
        except ParseError:
            pass
        amount = _as_money(cells.get("line_total", ""), ocr)
        if qty is not None and amount is not None:
            items.append(
                ParsedItem(
                    sku=cells.get("sku", "").strip(),
                    description=cells.get("description", "").strip(),
                    quantity=qty,
                    unit_price_paise=_as_money(cells.get("unit_price", ""), ocr),
                    line_total_paise=amount,
                    raw=cells,
                )
            )
            prev = line
            continue
        text_only = set(cells) <= {"description", "sku", "other"} and cells.get("description")
        close = line.top - prev.bottom < 1.2 * line.height
        if items and text_only and close:
            items[-1].description = f"{items[-1].description} {cells['description']}".strip()
            prev = line
            continue
        if items:  # first line that is neither an item nor a wrapped description
            end = li
            break
    return items, end, True


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #

def parse(lines: list[Line], *, ocr: bool = False) -> ParsedPO:
    po = ParsedPO()
    po.po_number, _ = _find(lines, PO_NUMBER_LABEL, _as_po_number)
    if not po.po_number:
        # No label found: fall back to anything shaped like "PO-2026-001".
        for ln in lines:
            m = re.search(r"\bP\.?O\.?[-/ ]?\d{2,4}[-/]\d{1,6}\b", ln.text, re.I)
            if m:
                po.po_number = normalize_po_number(m.group(0))
                po.warnings.append("PO number was found without a label; please confirm it")
                break

    date, _ = _find(lines, DATE_LABEL, _as_date)
    if date:
        po.po_date, po.po_date_raw = date

    po.vendor_name, _ = _find(lines, VENDOR_LABEL, _as_vendor)

    po.line_items, table_end, po.table_found = _parse_table(lines, ocr)

    # Prefer a total that appears after the table; else anywhere.
    money = lambda t: _as_money(t, ocr)  # noqa: E731
    for rx in TOTAL_LABELS:
        po.document_total_paise, _ = _find(lines, rx, money, start=table_end or 0)
        if po.document_total_paise is None and table_end:
            po.document_total_paise, _ = _find(lines, rx, money)
        if po.document_total_paise is not None:
            break

    if po.table_found and not po.line_items:
        po.warnings.append("Found the item table header but couldn't read any rows; please enter the line items")
    return po
