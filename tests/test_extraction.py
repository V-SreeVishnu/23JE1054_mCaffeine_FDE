"""Extraction tests: the four supplied samples, plus PDFs we generate."""
from pathlib import Path

import pytest

from app.extraction import UploadError, extract_po
from app.extraction.quality import assess
from tests import pdf_factory as f

SAMPLES = Path(__file__).parent / "fixtures"


def sample(name: str) -> bytes:
    return (SAMPLES / name).read_bytes()


def items(r):
    return [(i["sku"], i["description"], i["quantity"], i["unit_price_paise"], i["line_total_paise"])
            for i in r["line_items"]]


SAMPLE_1_ITEMS = [
    ("MC-001", "Body Wash 200ml", "500", 12000, 6000000),
    ("MC-014", "Coffee Face Scrub 100g", "300", 9500, 2850000),
    ("HY-203", "Sunscreen SPF50 50ml", "200", 18000, 3600000),
    ("MC-027", "Coffee Body Scrub with Arabica Extract and Walnut Shell 250g", "150", 21000, 3150000),
    ("HY-118", "Vitamin C Face Serum 30ml", "400", 24550, 9820000),
]


# ---- the four supplied samples ------------------------------------------- #

def test_sample_1_clean_digital():
    r = extract_po(sample("sample_1_digital.pdf"), allow_ocr=False)
    assert r["readable"] and r["extraction_method"] == "text_layer"
    assert r["po_number"] == "PO-2026-001"
    assert r["po_date"] == "2026-11-15"
    assert r["vendor_name"] == "ABC Industries"
    assert r["document_total_paise"] == 25420000
    assert items(r) == SAMPLE_1_ITEMS  # includes the wrapped MC-027 description
    assert r["totals_match"] is True
    assert r["validation"]["ok"], r["validation"]["errors"]


def test_sample_2_total_mismatch_is_flagged():
    r = extract_po(sample("sample_2_mismatch.pdf"), allow_ocr=False)
    assert r["po_number"] == "PO-2026-003"  # label is "P.O. #"
    assert r["po_date"] == "2026-11-20"  # 20.11.2026
    assert r["vendor_name"] == "XYZ Cosmetics LLP"
    assert r["document_total_paise"] == 14250000  # "INR 1,42,500.00"
    assert r["calculated_total_paise"] == 12450000
    assert r["totals_match"] is False
    v = r["validation"]
    assert not v["ok"]
    assert [e["field"] for e in v["errors"]] == ["document_total_paise"]
    assert v["checks"]["line_maths"] == "pass"  # each line is right; only the total is wrong


def test_sample_3_resent_has_same_po_number_as_sample_1():
    r1 = extract_po(sample("sample_1_digital.pdf"), allow_ocr=False)
    r3 = extract_po(sample("sample_3_resent.pdf"), allow_ocr=False)
    assert r3["po_number"] == r1["po_number"] == "PO-2026-001"
    assert r3["po_date"] == "2026-11-15"  # "15 Nov 2026"
    assert items(r3) == SAMPLE_1_ITEMS
    # A different file (different hash) with the same PO number: only the
    # PO-number UNIQUE constraint catches this, not a file-hash check.
    assert r3["file_sha256"] != r1["file_sha256"]


def test_sample_4_garbled_is_refused_without_ocr():
    r = extract_po(sample("sample_4_garbled.pdf"), allow_ocr=False)
    assert not r["readable"]
    assert r["extraction_method"] == "unreadable"
    assert r["quality"]["reason"] == "garbled"
    assert "can't be read automatically" in r["message"]
    # Nothing filled in: no garbage in the form.
    assert r["po_number"] is None and r["vendor_name"] is None and r["line_items"] == []


def test_sample_4_with_ocr():
    pytest.importorskip("rapidocr_onnxruntime")
    r = extract_po(sample("sample_4_garbled.pdf"), allow_ocr=True)
    assert r["readable"] and r["extraction_method"] == "ocr"
    assert r["po_number"] == "PO-2026-005"
    assert r["po_date"] == "2026-11-22"
    assert r["vendor_name"] == "Green Leaf Naturals"
    assert r["document_total_paise"] == 19140000  # "Rs. 1,91,400.00", "Grand Total"
    assert [(i[0], i[2], i[4]) for i in items(r)] == [
        ("HY-305", "600", 5280000), ("HY-311", "450", 5940000),
        ("MC-042", "1200", 3420000), ("HY-320", "1000", 4500000),
    ]
    assert r["validation"]["ok"], r["validation"]["errors"]
    assert "OCR" in r["warnings"][0]


# ---- readability gate ----------------------------------------------------- #

def test_scan_with_no_text_layer():
    r = extract_po(f.scanned_pdf(), allow_ocr=False)
    assert not r["readable"] and r["quality"]["reason"] == "no_text"
    assert "scan" in r["message"]


def test_ascii_gibberish_is_not_trusted():
    r = extract_po(f.ascii_gibberish_pdf(), allow_ocr=False)
    assert not r["readable"]
    assert r["quality"]["reason"] in {"garbled", "not_a_po"}


def test_readable_text_that_is_not_a_po():
    q = assess("Dear team, please find the minutes of yesterday's meeting attached. " * 3)
    assert not q.readable and q.reason == "not_a_po"


# ---- label and format variations ------------------------------------------ #

def test_other_labels_and_formats():
    pdf = f.po_pdf(
        header=[("Order No.", "PO-2026-077"), ("Date:", "5 Dec 2026"), ("Supplier:", "Leaf & Co")],
        columns=("Item Code", "Particulars", "Quantity", "Rate", "Line Total"),
        rows=[("A-1", "Widget", "1,200", "Rs. 10.50", "Rs. 12,600.00")],
        total_label="Grand Total", total_value="Rs. 12,600",
    )
    r = extract_po(pdf, allow_ocr=False)
    assert r["po_number"] == "PO-2026-077"
    assert r["po_date"] == "2026-12-05"
    assert r["vendor_name"] == "Leaf & Co"
    assert items(r) == [("A-1", "Widget", "1200", 1050, 1260000)]
    assert r["document_total_paise"] == 1260000
    assert r["validation"]["ok"], r["validation"]["errors"]


def test_line_maths_error_is_flagged_on_the_row():
    pdf = f.po_pdf(
        header=[("PO Number :", "PO-1"), ("PO Date :", "01/12/2026"), ("Vendor :", "ABC")],
        rows=[("S1", "Thing", "500", "120.00", "60,000.00"),
              ("S2", "Other", "300", "95.00", "2,850.00")],  # should be 28,500
        total_value="62,850.00",
    )
    r = extract_po(pdf, allow_ocr=False)
    errs = {e["field"] for e in r["validation"]["errors"]}
    assert errs == {"line_items[1].line_total_paise"}


def test_header_only_po_says_line_items_not_checked():
    pdf = f.po_pdf(header=[("PO Number :", "PO-2"), ("PO Date :", "01-12-2026"), ("Vendor :", "ABC")],
                   columns=(), rows=[], total_value="5,000.00")
    r = extract_po(pdf, allow_ocr=False)
    assert r["readable"] and r["line_items"] == []
    assert r["validation"]["checks"]["po_maths"] == "not_checked"


def test_table_continues_on_second_page():
    rows = [(f"S{i}", f"Item {i}", "2", "10.00", "20.00") for i in range(40)]
    pdf = f.po_pdf(header=[("PO Number :", "PO-3"), ("PO Date :", "01-12-2026"), ("Vendor :", "ABC")],
                   rows=rows, rows_per_page=25, total_value="800.00")
    r = extract_po(pdf, allow_ocr=False)
    assert r["page_count"] == 2
    assert len(r["line_items"]) == 40
    assert r["validation"]["ok"], r["validation"]["errors"]


def test_wrapped_description():
    pdf = f.po_pdf(header=[("PO Number :", "PO-4"), ("PO Date :", "01-12-2026"), ("Vendor :", "ABC")],
                   rows=[("S1", "Long name", "1", "5.00", "5.00"), ("S2", "Short", "1", "5.00", "5.00")],
                   wrap={0: "second line"}, total_value="10.00")
    r = extract_po(pdf, allow_ocr=False)
    assert [i["description"] for i in r["line_items"]] == ["Long name second line", "Short"]


# ---- upload checks -------------------------------------------------------- #

@pytest.mark.parametrize(
    "data,msg",
    [(b"", "empty"), (b"MZ\x90\x00 not a pdf", "not a PDF"), (b"%PDF-1.4" + b"0" * (5 * 1024 * 1024), "5 MB")],
)
def test_bad_uploads(data, msg):
    with pytest.raises(UploadError, match=msg):
        extract_po(data)


def test_truncated_pdf():
    with pytest.raises(UploadError, match="can't be opened"):
        extract_po(sample("sample_1_digital.pdf")[:500])
