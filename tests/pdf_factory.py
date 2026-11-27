"""Build small test PDFs in memory, for edge cases the four samples don't cover."""
from __future__ import annotations

import io
import random

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

W, H = A4


def po_pdf(
    *,
    header: list[tuple[str, str]] | None = None,
    columns=("SKU", "Description", "Qty", "Unit Price", "Amount"),
    col_x=(50, 120, 330, 400, 480),
    rows: list[tuple] = (),
    total_label: str = "PO TOTAL :",
    total_value: str | None = None,
    rows_per_page: int = 100,
    wrap: dict[int, str] | None = None,
) -> bytes:
    """A simple digital PO. `header` is a list of (label, value) pairs."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(230, H - 50, "PURCHASE ORDER")
    c.setFont("Helvetica", 10)
    y = H - 90
    for label, value in header or []:
        c.drawString(50, y, f"{label} {value}")
        y -= 16

    def table_header(y):
        c.setFont("Helvetica-Bold", 9.5)
        for x, name in zip(col_x, columns):
            c.drawString(x, y, name)
        c.setFont("Helvetica", 9.5)
        return y - 22

    y = table_header(y - 20)
    for i, row in enumerate(rows):
        if i and i % rows_per_page == 0:
            c.showPage()
            c.setFont("Helvetica", 9.5)
            y = table_header(H - 60)
        for x, cell in zip(col_x, row):
            c.drawString(x, y, str(cell))
        if wrap and i in wrap:
            y -= 12
            c.drawString(col_x[1], y, wrap[i])
        y -= 20
    if total_value is not None:
        c.setFont("Helvetica-Bold", 10)
        c.drawString(330, y - 10, f"{total_label} {total_value}")
    c.setFont("Helvetica", 8)
    c.drawString(50, y - 50, "Terms: Quote PO number on all invoices.")
    c.save()
    return buf.getvalue()


def scanned_pdf() -> bytes:
    """A page that is only an image: no text layer at all."""
    from PIL import Image, ImageDraw

    img = Image.new("L", (800, 1100), 255)
    d = ImageDraw.Draw(img)
    d.text((80, 80), "PURCHASE ORDER  PO Number : PO-9", fill=0)
    ib = io.BytesIO()
    img.save(ib, format="PNG")
    ib.seek(0)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    from reportlab.lib.utils import ImageReader

    c.drawImage(ImageReader(ib), 0, 0, W, H)
    c.save()
    return buf.getvalue()


def ascii_gibberish_pdf(seed: int = 1) -> bytes:
    """Text layer made of plain ASCII letters that are not words.

    A character-set check alone would pass this; the word-likeness and
    PO-label checks must catch it.
    """
    rnd = random.Random(seed)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFont("Helvetica", 10)
    y = H - 60
    for _ in range(30):
        words = ["".join(rnd.choice("bcdfghjklmnpqrstvwxz") for _ in range(rnd.randint(4, 9))) for _ in range(8)]
        c.drawString(50, y, " ".join(words))
        y -= 14
    c.save()
    return buf.getvalue()
