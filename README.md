# PEP Brands PO Desk

**Admission number:** 23JE1054 · **Name:** Sree Vishnu

A small internal tool that replaces the inbox-and-spreadsheet Purchase Order
process: Creators upload a PO PDF, the tool reads and checks it, and a Finance
Approver (never the PO's own creator) approves or rejects it with a reason.
Every action is recorded.

**Live URL:** https://po-desk-sb9m.onrender.com · Health: https://po-desk-sb9m.onrender.com/health · API docs: https://po-desk-sb9m.onrender.com/api/docs

> Hosted on Render's free tier (Singapore), with Neon Postgres and a private Supabase Storage bucket. The service sleeps after 15 minutes idle, so the first request can take about a minute. OCR is switched off on the live deployment (`OCR_ENABLED=false`) to fit the 512 MB free instance; sample 4 therefore opens for manual entry there.

## Test logins

| Username  | Password | Roles |
|-----------|----------|-------|
| creator1  | `PoDesk@2026` | Creator |
| creator2  | `PoDesk@2026` | Creator |
| approver1 | `PoDesk@2026` | Approver |
| lead1     | `PoDesk@2026` | Creator + Approver |

These are demo accounts created by `scripts/seed.py`. The password is supplied to the seed script through the `SEED_PASSWORD` environment variable on the host; it is not stored in the code.

## What works

- **Core A**: login (bcrypt), Creator/Approver roles, server-enforced status
  flow, append-only action history. All seven rules in section 3 are tested
  through the HTTP API (`tests/test_workflow.py`).
- **Core B**: hosted Postgres, PDFs in a private bucket with 5-minute signed
  links, `/health` that checks the DB, friendly errors with a reference id,
  one log line per request, secrets only in env vars.
- **Part 1 L1 + L2**: digital PDFs are read from the text layer into an
  editable review form with line items; every check from section 5 runs on
  the server, on upload and again on submit.
- **Samples**: 1 reads cleanly and submits; 2 is flagged (lines ₹1,24,500 vs
  printed ₹1,42,500) and submit is blocked until fixed; 3 is refused as a
  duplicate of PO-2026-001; 4 is recognised as unreadable and opened for manual
  entry (or read with OCR when the optional OCR package is installed).

## Architecture

```mermaid
flowchart LR
  B[Browser<br/>static HTML + JS] -->|HTTPS, session cookie| A[FastAPI app<br/>Render]
  A -->|SQL| D[(Postgres<br/>Neon)]
  A -->|S3 API| S[(Private bucket<br/>Supabase Storage)]
  B -.->|signed link, 5 min| S
```

One FastAPI service serves both the JSON API (`/api/...`) and the static UI.
The UI is just another API client; all rules live on the server.

### Request journey: "Upload"

1. **Browser** sends `POST /api/pos/upload` (multipart) with the session cookie.
2. **Backend, auth**: `current_user` hashes the cookie token, finds the
   session in Postgres, loads the user (401 if none); `require_creator` (403
   if not a Creator).
3. **Backend, file checks**: ≤ 5 MB (413), starts with `%PDF-` (415), opens
   cleanly (400 with the reason otherwise).
4. **Backend, extraction**: read the text layer with pdfplumber; score whether
   the text makes sense; parse header, line items and total. Unreadable → empty
   form plus a message, never garbage.
5. **Database**: INSERT the DRAFT, its line items and a CREATED history row in
   one transaction, not yet committed. A duplicate PO number fails here on the
   UNIQUE constraint → 409 "PO number … already exists", nothing stored.
6. **Storage**: put the original PDF at `pos/<uuid>.pdf` in the private bucket.
   If that fails → roll back, 503 with a friendly message.
7. **Database**: COMMIT. If the commit fails, delete the stored object.
8. **Response**: 201 with the PO, the check results (which fields fail and
   why) and its history; the browser shows the review form with failing fields
   highlighted.

## Readable vs unreadable PDFs

Code: `app/extraction/` (pure: PDF bytes in, PO dict out; no DB or storage).
Counting characters is not enough: `sample_4_garbled.pdf` has 374 characters
in its text layer, all symbol soup. The gate in `app/extraction/quality.py`
asks whether the text *makes sense*; only text passing all four tests is parsed:

| Test | Threshold | sample_1 | sample_4 text layer |
| --- | --- | --- | --- |
| Enough text (non-space chars) | ≥ 40 | 700 | 374 |
| Normal characters (letters, digits, punctuation, ₹) | ≥ 90% | 100% | 19.5% |
| Word-like tokens (letters with vowels, or number/code shapes) | ≥ 60% | 98% | 0% |
| PO labels present (order, total, qty, date, price, amount, vendor…) | ≥ 2 | 9 | 0 |

The failing test picks the message: `no_text` ("looks like a scan"),
`garbled` ("text layer is garbled") or `not_a_po`. If text passes but the
parser finds no PO number, total or line items, it is also treated as
unreadable, so the form is never filled with garbage or shown empty as "read".

**Parsing** (`parser.py`) is label-based, not position-based, so a new
template works: "PO Number" / "P.O. #" / "Order No." / "Purchase Order No.",
"PO Date" / "Order Date", "Vendor" / "Supplier", "PO TOTAL" / "Grand Total".
The value is taken after the label, to its right, or directly below it
(sample 4's boxed grid), and must pass a per-field check. Line items: find
the header row (Qty + price/rate + amount), draw column boundaries from the
header words' x-positions, drop each phrase into the column its centre falls
in, ignore unknown columns (sample 4's "Sr."), and join description-only
lines to the item above (wrapped descriptions).

**OCR (optional challenge, done).** If the text layer fails the gate and
OCR is enabled, each page is rendered at 100 dpi and read with RapidOCR
(PaddleOCR models on ONNX Runtime; pip-only, no system Tesseract). Its
phrases go through the **same gate, parser and checks**. Sample 4 reads
fully: PO-2026-005, 22-11-2026, Green Leaf Naturals, 4 lines, Rs. 1,91,400.00,
all checks pass (~1 s, ~300 MB RAM). Install with `requirements-ocr.txt`;
switch with `OCR_ENABLED`. Without it, unreadable PDFs fall back to manual entry.

Where OCR fails: it drops spaces ("NiacinamideFace Toner150ml" at 200 dpi),
confuses O/0, l/1, S/5, and misses faint, tilted or handwritten text. Number
cells get an O→0, l→1, S→5 fix; a misread digit almost always breaks
qty × price or the PO total, which the maths checks flag; and OCR results
always carry a "check every value against the PDF" warning.

## Permissions: 401 / 403 / 404 and where they live

- **401**: no or expired session. `app/auth.py` `current_user`, a dependency
  of every `/api` route except login.
- **403**: you can see the PO but may not do this: wrong role
  (`require_approver`, `require_creator` in `app/auth.py`), deciding your own
  PO, or editing someone else's (`app/workflow.py`).
- **404 for other creators' POs**: we chose 404 over 403 because ids are
  sequential; 403 would confirm that a PO with that id exists. Visibility is a
  WHERE clause in `workflow.visible_clause`, so it can't be forgotten.
- **409**: wrong state (approve twice, edit a locked PO) or duplicate PO number.
- **422**: checks fail on submit, reject without a reason, bad input.

Full rule-by-rule table and reasoning: [docs/AUTH_AND_WORKFLOW.md](docs/AUTH_AND_WORKFLOW.md).

## Run locally

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env          # set DATABASE_URL (Postgres) and SEED_PASSWORD
python -m scripts.seed        # creates tables + the four test users
uvicorn app.main:app --reload # http://localhost:8000
pytest                        # SQLite by default
TEST_DATABASE_URL=postgresql+psycopg://... pytest   # also runs the concurrency test
```

## Key decisions and libraries

- **FastAPI + SQLAlchemy 2 + Postgres**: Python has the best PDF tooling
  (pdfplumber); one small service is easy to explain and deploy.
- **No frontend framework**: plain HTML/JS, no build step. The UI isn't scored,
  and fewer moving parts.
- **Own auth** (bcrypt + server-side sessions) rather than an auth service:
  it's small, and revocable sessions are simpler to reason about than JWTs.
- **Money as integer paise, dates as SQL DATE, duplicates via UNIQUE.**
- **Approve/reject as a conditional UPDATE** so two simultaneous clicks can't
  both succeed.
- No starter template was used.

## Known limitations / next steps

- No login rate limiting yet.
- `create_all` instead of Alembic migrations.
- Scanned PDFs need the optional OCR package; OCR output still goes through
  every check.
- Extraction: tables need a recognisable header row (Qty and Amount column
  names); otherwise header fields are read and the user types the lines.
- Extraction: columns whose text nearly touches can merge (column gaps were
  ≥ 28pt in every sample); a vendor name wrapped onto two lines keeps line one.
- Dates are assumed day-first: 03/04/2026 is 3 April.
- Non-Latin text layers (e.g. Hindi) fail the character test and fall back to
  OCR or manual entry.
- OCR runs inside the upload request; at scale it belongs in a background
  job, cached by file SHA-256.

## AI transcript

The project was developed with assistance from Claude across multiple related sessions within the same project. Separate sessions covered architecture and planning, authentication and approval workflows, PDF extraction, debugging, testing and deployment.

The cleaned and identity-normalized transcript, with sensitive credentials and unnecessary internal identifiers redacted, is included in [`ai-session/conversation.md`](ai-session/conversation.md).

The transcript preserves the relevant development interactions and tool activity. It is an edited copy of the original export, not an unmodified raw export.
