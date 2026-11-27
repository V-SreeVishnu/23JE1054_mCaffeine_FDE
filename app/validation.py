"""PO checks from section 5 of the brief, as pure functions.

No database, no web framework: the upload route calls `validate_po` to show
problems on the review form, and the submit route calls it AGAIN on whatever
the browser sent, because the browser can't be trusted.

Money is never a float. Every amount is parsed with `Decimal` and stored as
integer paise (1 rupee = 100 paise), so 0.1 + 0.2 style rounding errors can't
creep into totals. Dates are stored as ISO `YYYY-MM-DD`.

Check 5 (duplicates) is enforced by the database's UNIQUE constraint on the
PO number. This module only provides `normalize_po_number`, so that
"po-2026-001 " and "PO–2026–001" (en dash) are stored the same way and the
constraint actually catches them.
"""
from __future__ import annotations

import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

# A line or PO total may differ from the computed value by at most Rs 1.
TOLERANCE_PAISE = 100

# --------------------------------------------------------------------------- #
# Money
# --------------------------------------------------------------------------- #

# Currency markers we strip, longest first so "Rs." is removed before "Rs".
_CURRENCY_RE = re.compile(r"(₹|\bINR\b|\bRs\.?|\bRupees\b|/-$)", re.IGNORECASE)
_NUMBER_RE = re.compile(r"^-?\d+(\.\d+)?$")


class ParseError(ValueError):
    """Raised when a value can't be read. The message is safe to show users."""


def parse_decimal(value: Any) -> Decimal:
    """Parse a number that may carry a currency marker and commas.

    "₹1,24,500.00", "Rs. 124500", "INR 1,24,500", "124,500", 124500 and
    Decimal("124500") all give Decimal("124500"). Indian (1,24,500) and
    western (124,500) digit grouping are both accepted: commas are only
    separators, never decimal points.
    """
    if isinstance(value, bool) or value is None:
        raise ParseError("is missing")
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        # Accept floats from JSON clients but go through str() so 0.1 stays 0.1.
        return Decimal(str(value))
    text = str(value).strip()
    if not text:
        raise ParseError("is missing")
    text = _CURRENCY_RE.sub("", text)
    text = text.replace(",", "").replace(" ", "").replace(" ", "")
    if text.startswith("(") and text.endswith(")"):  # accounting negative
        text = "-" + text[1:-1]
    if not _NUMBER_RE.match(text):
        raise ParseError(f"'{value}' is not a valid number")
    try:
        return Decimal(text)
    except InvalidOperation as exc:  # pragma: no cover - regex already guards
        raise ParseError(f"'{value}' is not a valid number") from exc


def parse_money(value: Any) -> int | None:
    """Parse an amount to integer paise. "₹1,24,500.00" -> 12450000.

    Empty input (None or "") gives None; anything unreadable raises
    ParseError (a ValueError) with a message that is safe to show.
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    amount = parse_decimal(value)
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def paise_to_str(paise: int | None) -> str | None:
    """12450000 -> "124500.00" (a plain decimal string, no float)."""
    if paise is None:
        return None
    sign = "-" if paise < 0 else ""
    paise = abs(paise)
    return f"{sign}{paise // 100}.{paise % 100:02d}"


def format_inr(paise: int | None) -> str:
    """12450000 -> "₹1,24,500.00" with Indian digit grouping, for display."""
    if paise is None:
        return ""
    sign = "-" if paise < 0 else ""
    rupees, p = divmod(abs(paise), 100)
    s = str(rupees)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join(groups + [tail])
    return f"{sign}₹{s}.{p:02d}"


def parse_quantity(value: Any) -> Decimal:
    """Quantities are usually whole units but may be fractional (kg, litres)."""
    qty = parse_decimal(value)
    if qty != qty.quantize(Decimal("0.001")):
        raise ParseError("can have at most 3 decimal places")
    # Note: Decimal("500").normalize() is Decimal("5E+2"), whose str() is "5E+2".
    # quantize() keeps plain notation: "500", "1.5".
    if qty == qty.to_integral_value():
        return qty.quantize(Decimal("1"))
    return Decimal(format(qty.normalize(), "f"))


# --------------------------------------------------------------------------- #
# Dates
# --------------------------------------------------------------------------- #

_MONTHS = {
    m: i
    for i, names in enumerate(
        [
            ("jan", "january"), ("feb", "february"), ("mar", "march"),
            ("apr", "april"), ("may",), ("jun", "june"), ("jul", "july"),
            ("aug", "august"), ("sep", "sept", "september"),
            ("oct", "october"), ("nov", "november"), ("dec", "december"),
        ],
        start=1,
    )
    for m in names
}
_ISO_RE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")
_DMY_RE = re.compile(r"^(\d{1,2})\s*[-/.]\s*(\d{1,2})\s*[-/.]\s*(\d{2}|\d{4})$")
_DMONY_RE = re.compile(r"^(\d{1,2})(?:st|nd|rd|th)?[\s\-/.,]*([A-Za-z]+)\.?[\s\-/.,]*(\d{2}|\d{4})$")


def parse_date(value: Any) -> str | None:
    """Return an ISO date string. Day-month-year is assumed (brief, section 5).

    Accepts 15-11-2026, 15/11/2026, 15.11.2026, 15 Nov 2026, 15-Nov-26 and
    2026-11-15 (what an HTML date input sends).
    """
    if isinstance(value, date):
        return value.isoformat()
    text = str(value or "").strip()
    if not text:
        return None
    if m := _ISO_RE.match(text):
        y, mo, d = (int(g) for g in m.groups())
    elif m := _DMY_RE.match(text):
        d, mo, y = (int(g) for g in m.groups())
    elif m := _DMONY_RE.match(text):
        d, mon, y = int(m.group(1)), m.group(2).lower(), int(m.group(3))
        if mon not in _MONTHS:
            raise ParseError(f"'{value}' is not a date we recognise")
        mo = _MONTHS[mon]
    else:
        raise ParseError(f"'{value}' is not a date we recognise (use DD-MM-YYYY)")
    if y < 100:
        y += 2000
    try:
        return date(y, mo, d).isoformat()
    except ValueError as exc:
        raise ParseError(f"'{value}' is not a real calendar date") from exc


def format_date(iso: str | None) -> str:
    """"2026-11-15" -> "15-11-2026" for display."""
    if not iso:
        return ""
    y, m, d = iso.split("-")
    return f"{d}-{m}-{y}"


# --------------------------------------------------------------------------- #
# PO number
# --------------------------------------------------------------------------- #

_DASHES = dict.fromkeys(map(ord, "‐‑‒–—−"), "-")


def normalize_po_number(value: Any) -> str:
    """Canonical form used for storage and the UNIQUE constraint.

    Trims, upper-cases, turns typographic dashes into "-" and removes spaces
    around separators, so "po – 2026-001 " == "PO-2026-001".
    """
    text = str(value or "").translate(_DASHES).strip().upper()
    text = re.sub(r"\s*([-/])\s*", r"\1", text)
    return re.sub(r"\s+", " ", text)


# --------------------------------------------------------------------------- #
# The checks
# --------------------------------------------------------------------------- #

def _first(d: dict, *keys: str) -> Any:
    for k in keys:
        if d.get(k) not in (None, ""):
            return d[k]
    return None


def _read_money(d: dict, key: str) -> int | None:
    """Read `<key>_paise` (int) if the caller sent it, else parse `<key>`.

    The app sends integer paise; a raw display value ("₹1,24,500.00") is also
    accepted so the same function works on extractor output and API clients.
    """
    pk = f"{key}_paise"
    if pk in d and d[pk] is not None:
        v = d[pk]
        if isinstance(v, bool) or not isinstance(v, int):
            raise ParseError(f"'{v}' is not a whole number of paise")
        return v
    return parse_money(d.get(key))


def validate_po(po: dict) -> dict:
    """Run every check in section 5 and return what the UI and the API need.

    Input: the PO as the review form (or the extractor) sends it. Values may
    be strings in any supported format or already-normalised numbers; money
    may come as `<field>_paise` integers.

    Output::

        {
          "ok": bool,                      # True -> may be submitted
          "errors":   [{"field": "line_items[2].line_total_paise", "message": "..."}],
          "warnings": [{"field": "line_items", "message": "Line items not checked"}],
          "checks": {"required": "pass"|"fail", "numbers": ..., "line_maths": ...,
                     "po_maths": "pass"|"fail"|"not_checked",
                     "line_items_checked": bool, "calculated_total_paise": int|None,
                     "totals_match": bool|None},
          "normalized": {...}              # clean values to store (paise, ISO date)
        }

    `field` names the stored field ("po_number", "document_total_paise",
    "line_items[2].quantity") so the form can highlight the exact input.
    """
    errors: list[dict] = []
    warnings: list[dict] = []
    checks = {"required": "pass", "numbers": "pass", "line_maths": "pass", "po_maths": "pass"}

    def err(field: str, message: str, check: str) -> None:
        errors.append({"field": field, "message": message})
        checks[check] = "fail"

    # ---- Check 1: required header fields --------------------------------- #
    po_number = normalize_po_number(po.get("po_number"))
    if not po_number:
        err("po_number", "PO number is required", "required")
    elif not re.search(r"\d", po_number) or len(po_number) > 64:
        err("po_number", f"'{po_number}' doesn't look like a PO number", "required")

    po_date = None
    raw_date = po.get("po_date")
    if raw_date in (None, ""):
        err("po_date", "PO date is required", "required")
    else:
        try:
            po_date = parse_date(raw_date)
        except ParseError as e:
            err("po_date", f"PO date {e}", "required")

    vendor = re.sub(r"\s+", " ", str(po.get("vendor_name") or "")).strip()
    if not vendor:
        err("vendor_name", "Vendor is required", "required")
    elif len(vendor) > 200:
        err("vendor_name", "Vendor name is too long (200 characters max)", "required")

    total_paise = None
    try:
        total_paise = _read_money(po, "document_total")
        if total_paise is None:
            err("document_total_paise", "PO total is required", "required")
        elif total_paise <= 0:
            err("document_total_paise", "PO total must be greater than zero", "numbers")
    except ParseError as e:
        err("document_total_paise", f"PO total {e}", "numbers")

    # ---- Checks 2 and 3: each line item ---------------------------------- #
    items_in = po.get("line_items") or []
    items_out: list[dict] = []
    line_sum = 0
    line_sum_complete = True
    for i, item in enumerate(items_in):
        f = f"line_items[{i}]"
        qty = unit = line = None
        try:
            qty = parse_quantity(item.get("quantity"))
            if qty <= 0:
                err(f"{f}.quantity", f"Line {i + 1}: quantity must be positive", "numbers")
        except ParseError as e:
            err(f"{f}.quantity", f"Line {i + 1}: quantity {e}", "numbers")
        try:
            unit = _read_money(item, "unit_price")
            if unit is None:
                err(f"{f}.unit_price_paise", f"Line {i + 1}: unit price is missing", "numbers")
            elif unit <= 0:
                err(f"{f}.unit_price_paise", f"Line {i + 1}: unit price must be positive", "numbers")
        except ParseError as e:
            err(f"{f}.unit_price_paise", f"Line {i + 1}: unit price {e}", "numbers")
        try:
            line = _read_money(item, "line_total")
            if line is None:
                err(f"{f}.line_total_paise", f"Line {i + 1}: line total is missing", "numbers")
            elif line <= 0:
                err(f"{f}.line_total_paise", f"Line {i + 1}: line total must be positive", "numbers")
        except ParseError as e:
            err(f"{f}.line_total_paise", f"Line {i + 1}: line total {e}", "numbers")

        if qty is not None and unit is not None and line is not None:
            expected = int((qty * unit).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            if abs(expected - line) > TOLERANCE_PAISE:
                err(
                    f"{f}.line_total_paise",
                    f"Line {i + 1}: {qty} × {format_inr(unit)} = {format_inr(expected)}, "
                    f"but the line total says {format_inr(line)}",
                    "line_maths",
                )
        if line is None:
            line_sum_complete = False
        else:
            line_sum += line

        sku = str(item.get("sku") or "").strip()
        desc = re.sub(r"\s+", " ", str(item.get("description") or "")).strip()
        if not sku and not desc:
            err(f"{f}.description", f"Line {i + 1}: enter a SKU or a description", "required")
        items_out.append(
            {
                "sku": sku,
                "description": desc,
                "quantity": str(qty) if qty is not None else None,
                "unit_price_paise": unit,
                "line_total_paise": line,
            }
        )

    # ---- Check 4: lines add up to the PO total --------------------------- #
    if not items_in:
        checks["po_maths"] = "not_checked"
        warnings.append({"field": "line_items", "message": "Line items not checked: this PO has no line items"})
    elif total_paise is not None and line_sum_complete:
        if abs(line_sum - total_paise) > TOLERANCE_PAISE:
            err(
                "document_total_paise",
                f"Line items add up to {format_inr(line_sum)}, but the PO total says "
                f"{format_inr(total_paise)} (difference {format_inr(abs(total_paise - line_sum))})",
                "po_maths",
            )
    else:
        checks["po_maths"] = "not_checked"

    calculated = line_sum if items_in and line_sum_complete else None
    checks["line_items_checked"] = bool(items_in)
    checks["calculated_total_paise"] = calculated
    checks["totals_match"] = (
        None if calculated is None or total_paise is None
        else abs(calculated - total_paise) <= TOLERANCE_PAISE
    )
    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "checks": checks,
        "normalized": {
            "po_number": po_number or None,
            "po_date": po_date,
            "vendor_name": vendor or None,
            "document_total_paise": total_paise,
            "calculated_total_paise": calculated,
            "line_items": items_out,
        },
    }
