"""PDF -> PO fields. One public function: `extract_po(pdf_bytes)`.

Pipeline
--------
1. Check the upload is a real PDF of sane size (`check_pdf_upload`).
2. Read the text layer with pdfplumber (words + x/y positions).
3. Readability gate (`quality.assess`): is it enough text, made of normal
   characters, word-like, and does it mention PO things? A scan fails on
   "enough text"; sample 4 fails on "normal characters".
4. If readable: parse it (`parser.parse`). If nothing PO-like is found, treat
   it as unreadable rather than returning an empty form that looks "read".
5. If not readable and OCR is enabled: render the page, OCR it, run the SAME
   gate and the SAME parser on the OCR text.
6. Run every validation check on the result, exactly as on submit.

The result never contains garbage: if we can't read the PDF, the fields are
empty, `readable` is False, and `message` tells the user to type them in.

This module is pure (bytes in, dict out). It never touches the database or
storage, which keeps it easy to test and to reason about.
"""
from __future__ import annotations

import hashlib
import io
import logging
import time

import pdfplumber

from ..validation import paise_to_str, validate_po
from . import sources
from .parser import ParsedPO, parse
from .quality import assess

log = logging.getLogger(__name__)

MAX_BYTES = 5 * 1024 * 1024

MESSAGES = {
    "no_text": "This PDF looks like a scan (it has no text we can read). "
               "Please fill in the PO details by hand from the PDF.",
    "garbled": "This PDF's text can't be read automatically (its text layer is garbled). "
               "Please fill in the PO details by hand from the PDF.",
    "not_a_po": "We read the text in this PDF but couldn't find PO details in it. "
                "Please fill in the PO details by hand from the PDF.",
}


class UploadError(ValueError):
    """The upload itself is unacceptable. Message is safe to show (HTTP 400/413)."""


def check_pdf_upload(data: bytes, max_bytes: int = MAX_BYTES) -> None:
    """Cheap checks before we spend CPU: size and the %PDF magic bytes.

    Never trust the filename or the browser's Content-Type: a .exe renamed
    to .pdf has the wrong first bytes.
    """
    if not data:
        raise UploadError("The file is empty.")
    if len(data) > max_bytes:
        raise UploadError(f"The file is larger than {max_bytes // (1024 * 1024)} MB.")
    if not data[:1024].lstrip().startswith(b"%PDF-"):
        raise UploadError("This file is not a PDF.")


def _empty_result(sha: str) -> dict:
    return {
        "po_number": None,
        "po_date": None,
        "po_date_raw": None,
        "vendor_name": None,
        "line_items": [],
        "document_total": None,
        "document_total_paise": None,
        "calculated_total": None,
        "calculated_total_paise": None,
        "totals_match": None,
        "extraction_method": "unreadable",
        "readable": False,
        "message": None,
        "warnings": [],
        "quality": None,
        "file_sha256": sha,
        "page_count": 0,
    }


def _fill(result: dict, po: ParsedPO, method: str) -> None:
    result["po_number"] = po.po_number
    result["po_date"] = po.po_date
    result["po_date_raw"] = po.po_date_raw
    result["vendor_name"] = po.vendor_name
    result["document_total_paise"] = po.document_total_paise
    result["document_total"] = paise_to_str(po.document_total_paise)
    result["line_items"] = [
        {
            "sku": it.sku,
            "description": it.description,
            "quantity": str(it.quantity) if it.quantity is not None else None,
            "unit_price": paise_to_str(it.unit_price_paise),
            "unit_price_paise": it.unit_price_paise,
            "line_total": paise_to_str(it.line_total_paise),
            "line_total_paise": it.line_total_paise,
        }
        for it in po.line_items
    ]
    result["extraction_method"] = method
    result["readable"] = True
    result["warnings"] += po.warnings
    missing = [k for k in ("po_number", "po_date", "vendor_name", "document_total_paise") if not result[k]]
    if missing:
        result["warnings"].append("Couldn't find: " + ", ".join(m.replace("_paise", "") for m in missing))


def extract_po(pdf_bytes: bytes, *, allow_ocr: bool | None = None) -> dict:
    """Read a PO PDF. Returns the brief's JSON shape plus status fields.

    Keys: po_number, po_date (ISO), po_date_raw, vendor_name, line_items
    [{sku, description, quantity (str), unit_price (str), unit_price_paise,
    line_total (str), line_total_paise}], document_total(_paise),
    calculated_total(_paise), totals_match, extraction_method
    ("text_layer" | "ocr" | "unreadable"), readable, message, warnings,
    quality, file_sha256, page_count, validation (output of validate_po).

    Raises UploadError for files that aren't usable PDFs at all.
    """
    check_pdf_upload(pdf_bytes)
    started = time.monotonic()
    sha = hashlib.sha256(pdf_bytes).hexdigest()
    result = _empty_result(sha)
    use_ocr = sources.ocr_enabled() if allow_ocr is None else allow_ocr

    try:
        pdf = pdfplumber.open(io.BytesIO(pdf_bytes))
    except Exception as exc:  # pdfminer raises many types for broken/encrypted files
        log.warning("pdf open failed sha=%s err=%s", sha[:12], exc)
        raise UploadError("This PDF can't be opened (it may be damaged or password-protected).") from exc

    with pdf:
        result["page_count"] = len(pdf.pages)
        try:
            lines, text = sources.text_layer_lines(pdf)
        except Exception as exc:
            log.warning("text layer read failed sha=%s err=%s", sha[:12], exc)
            lines, text = [], ""
        q = assess(text)
        reason = q.reason
        result["quality"] = {"source": "text_layer", **q.__dict__}

        if q.readable:
            po = parse(lines)
            if po.found_anything:
                _fill(result, po, "text_layer")
            else:
                reason = "not_a_po"

        if not result["readable"] and use_ocr:
            try:
                o_lines, o_text, conf = sources.ocr_lines(pdf)
                oq = assess(o_text)
                result["quality"]["ocr"] = {**oq.__dict__, "mean_confidence": round(conf, 3)}
                if oq.readable:
                    po = parse(o_lines, ocr=True)
                    if po.found_anything:
                        _fill(result, po, "ocr")
                        result["warnings"].insert(
                            0,
                            "This PDF was read with OCR (it has no usable text layer). "
                            "OCR can misread characters: check every value against the PDF.",
                        )
            except ImportError:
                log.info("OCR requested but rapidocr is not installed; skipping")
            except Exception:
                log.exception("OCR failed sha=%s", sha[:12])

    if not result["readable"]:
        result["message"] = MESSAGES.get(reason, MESSAGES["not_a_po"])

    v = validate_po(result)
    result["calculated_total_paise"] = v["checks"]["calculated_total_paise"]
    result["calculated_total"] = paise_to_str(result["calculated_total_paise"])
    result["totals_match"] = v["checks"]["totals_match"]
    result["validation"] = v
    log.info(
        "extracted sha=%s method=%s readable=%s reason=%s po=%s items=%d errors=%d in %.0fms",
        sha[:12], result["extraction_method"], result["readable"], reason, result["po_number"],
        len(result["line_items"]), len(v["errors"]), (time.monotonic() - started) * 1000,
    )
    return result


__all__ = ["extract_po", "check_pdf_upload", "UploadError"]
