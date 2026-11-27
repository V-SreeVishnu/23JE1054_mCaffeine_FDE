from decimal import Decimal

import pytest

from app.validation import (
    ParseError,
    format_inr,
    normalize_po_number,
    parse_date,
    parse_money,
    parse_quantity,
    validate_po,
)


# ---- money ---------------------------------------------------------------- #

@pytest.mark.parametrize(
    "raw",
    ["₹1,24,500.00", "Rs. 124500", "INR 1,24,500", "124,500", "Rs.1,24,500", "1,24,500/-",
     " ₹ 1,24,500.00 ", 124500, Decimal("124500"), "124500.004"],
)
def test_brief_money_formats_parse_to_same_paise(raw):
    assert parse_money(raw) == 12_450_000


@pytest.mark.parametrize("raw", ["abc", "1.2.3", "₹", "12,34.5x", "1e5", "--5"])
def test_garbage_money_raises_value_error(raw):
    with pytest.raises(ValueError):
        parse_money(raw)


def test_empty_money_is_none():
    assert parse_money(None) is None
    assert parse_money("  ") is None


def test_money_never_uses_float_rounding():
    # 0.1 + 0.2 != 0.3 in floats; in paise it is exact.
    assert parse_money("0.10") + parse_money("0.20") == parse_money("0.30")
    assert parse_money(245.5) == 24550


def test_format_inr_uses_indian_grouping():
    assert format_inr(12_450_000) == "₹1,24,500.00"
    assert format_inr(2_542_0000) == "₹2,54,200.00"
    assert format_inr(9_99_00) == "₹999.00"


def test_quantity_keeps_plain_notation():
    assert str(parse_quantity("500")) == "500"
    assert str(parse_quantity("1,200")) == "1200"
    assert str(parse_quantity("2.50")) == "2.5"
    with pytest.raises(ParseError):
        parse_quantity("1.2345")


# ---- dates ---------------------------------------------------------------- #

@pytest.mark.parametrize(
    "raw", ["15-11-2026", "15/11/2026", "15.11.2026", "15 Nov 2026", "15-Nov-2026", "15 November 2026",
            "15th Nov, 2026", "2026-11-15", "15-11-26"],
)
def test_brief_date_formats(raw):
    assert parse_date(raw) == "2026-11-15"


def test_dates_are_day_first():
    assert parse_date("03/04/2026") == "2026-04-03"


@pytest.mark.parametrize("raw", ["31-02-2026", "15-13-2026", "Nov 2026", "yesterday"])
def test_bad_dates_raise(raw):
    with pytest.raises(ValueError):
        parse_date(raw)


# ---- PO number ------------------------------------------------------------ #

def test_po_number_normalisation_makes_duplicates_collide():
    assert normalize_po_number(" po-2026-001 ") == "PO-2026-001"
    assert normalize_po_number("PO–2026–001") == "PO-2026-001"  # en dashes
    assert normalize_po_number("PO - 2026 - 001") == "PO-2026-001"


# ---- validate_po ---------------------------------------------------------- #

def good_po(**over):
    po = {
        "po_number": "PO-2026-001",
        "po_date": "2026-11-15",
        "vendor_name": "ABC Industries",
        "document_total_paise": 12_450_000,
        "line_items": [
            {"sku": "MC-001", "description": "Body Wash 200ml", "quantity": Decimal(500),
             "unit_price_paise": 12_000, "line_total_paise": 6_000_000},
            {"sku": "MC-014", "description": "Coffee Face Scrub 100g", "quantity": Decimal(300),
             "unit_price_paise": 9_500, "line_total_paise": 2_850_000},
            {"sku": "HY-203", "description": "Sunscreen SPF50 50ml", "quantity": Decimal(200),
             "unit_price_paise": 18_000, "line_total_paise": 3_600_000},
        ],
    }
    po.update(over)
    return po


def fields(result):
    return {e["field"] for e in result["errors"]}


def test_good_po_passes():
    r = validate_po(good_po())
    assert r["ok"], r["errors"]
    assert r["checks"]["totals_match"] is True
    assert r["checks"]["calculated_total_paise"] == 12_450_000


def test_brief_example_mismatch_142500_vs_124500_is_flagged():
    r = validate_po(good_po(document_total_paise=14_250_000))
    assert not r["ok"]
    assert fields(r) == {"document_total_paise"}
    assert r["checks"]["po_maths"] == "fail"
    assert r["checks"]["totals_match"] is False
    assert "₹1,24,500.00" in r["errors"][0]["message"] and "₹1,42,500.00" in r["errors"][0]["message"]


def test_typo_120000_as_12000_is_flagged_on_the_line():
    po = good_po()
    po["line_items"][0]["line_total_paise"] = 600_000  # ₹6,000 instead of ₹60,000
    r = validate_po(po)
    assert "line_items[0].line_total_paise" in fields(r)
    assert r["checks"]["line_maths"] == "fail"


def test_within_one_rupee_tolerance_passes():
    po = good_po(document_total_paise=12_450_099)
    po["line_items"][0]["line_total_paise"] = 6_000_050
    assert validate_po(po)["ok"]


def test_just_over_one_rupee_fails():
    assert not validate_po(good_po(document_total_paise=12_450_101))["ok"]


def test_required_fields():
    r = validate_po({"line_items": []})
    assert {"po_number", "po_date", "vendor_name", "document_total_paise"} <= fields(r)
    assert r["checks"]["required"] == "fail"


def test_no_line_items_is_not_checked_not_passed():
    r = validate_po(good_po(line_items=[]))
    assert r["ok"]  # header-only PO may be submitted...
    assert r["checks"]["po_maths"] == "not_checked"  # ...but we say we didn't check
    assert r["checks"]["line_items_checked"] is False
    assert any("Line items not checked" in w["message"] for w in r["warnings"])


@pytest.mark.parametrize("qty", [Decimal(0), Decimal(-5), "abc", None])
def test_quantity_must_be_positive_number(qty):
    po = good_po()
    po["line_items"][1]["quantity"] = qty
    assert "line_items[1].quantity" in fields(validate_po(po))


def test_unit_price_must_be_positive():
    po = good_po()
    po["line_items"][2]["unit_price_paise"] = 0
    assert "line_items[2].unit_price_paise" in fields(validate_po(po))


def test_raw_display_values_are_accepted_too():
    r = validate_po({
        "po_number": "PO-1", "po_date": "15.11.2026", "vendor_name": "X",
        "document_total": "INR 1,24,500",
        "line_items": [{"sku": "A", "description": "a", "quantity": "1", "unit_price": "Rs. 124500",
                        "line_total": "₹1,24,500.00"}],
    })
    assert r["ok"], r["errors"]
    assert r["normalized"]["po_date"] == "2026-11-15"


def test_bool_is_not_money():
    with pytest.raises(ValueError):
        parse_money(True)
    r = validate_po(good_po(document_total_paise=True))
    assert "document_total_paise" in fields(r)
