# Login, roles and the approval workflow — how it works and why

This is the "defend it in the interview" companion to the code. Each section
says what the code does, where it lives, and the trade-off behind it.

## 1. Login and password storage (`app/auth.py`)

- **Passwords are hashed with bcrypt, cost 12** (`hash_password`). bcrypt is
  deliberately slow (~0.25 s per guess) and salts every hash, so a stolen
  `users` table can't be reversed with a lookup table and is expensive to
  brute-force. The plaintext is never stored or logged.
- **Same answer for wrong user and wrong password.** `authenticate` runs a
  dummy bcrypt check when the username doesn't exist, so the response time and
  the message ("Wrong username or password.") are identical. An attacker can't
  use the login form to find out which usernames exist.
- **Server-side sessions, not JWTs.** On login we create a random 256-bit token
  (`secrets.token_urlsafe(32)`), put it in a cookie, and store only its
  **SHA-256 hash** in `auth_sessions`. Why:
  - Logout really logs you out: the row is deleted and the old cookie stops
    working at once (tested in `test_logout_revokes_session`). A JWT stays
    valid until it expires.
  - Disabling a user (`is_active = false`) takes effect on their next request.
  - A leaked DB dump holds hashes, which can't be replayed as cookies.
  - Cost: one indexed DB lookup per request. Trivial at this scale.
- **Cookie flags**: `HttpOnly` (JavaScript, and so an XSS bug, can't read it),
  `Secure` in production (HTTPS only), `SameSite=Lax` (the browser won't send
  it on a cross-site POST, which blocks the classic CSRF attack), 12-hour expiry.
- **Roles are re-read from the database on every request** (`current_user`
  loads the user row). Nothing about permissions is trusted from the client.

## 2. Roles

Two booleans on `users`: `is_creator`, `is_approver`. Not a single "role"
column, because `lead1` must be both. The code always asks a capability
question ("may this user approve?"), never "what type of user is this?".

| User      | Creator | Approver |
|-----------|---------|----------|
| creator1  | ✓       |          |
| creator2  | ✓       |          |
| approver1 |         | ✓        |
| lead1     | ✓       | ✓        |

## 3. Where each rule from the brief is enforced

All checks run on the server. The UI hides buttons only as a convenience; the
tests call the API directly, the way curl or Postman would.

| # | Rule | Where | Status code |
|---|------|-------|-------------|
| 1 | No valid login → refused | `auth.current_user` (every route depends on it) | 401 |
| 2 | Only Approvers approve/reject | `auth.require_approver` | 403 |
| – | Only Creators create/upload/edit/submit | `auth.require_creator` | 403 |
| 3 | Nobody decides their own PO, whatever their roles | `workflow.decide`: a pre-check **and** `created_by_id <> me` in the UPDATE's WHERE | 403 |
| 4 | Creators see only their own POs | `workflow.visible_clause` + `get_visible_po` | **404** |
| 4 | Only the owner edits/submits; only in DRAFT/REJECTED | `workflow.update_po` / `submit` | 403 / 409 |
| 5 | Only SUBMITTED can be decided; second approve refused | conditional UPDATE in `workflow.decide` | 409 |
| 6 | Reject needs a non-empty reason (whitespace doesn't count) | `workflow.decide` | 422 |
| 7 | Approvers see all non-draft POs, never edit | `visible_clause`; owner check in `update_po` | 403 |
| – | Checks re-run on submit, whatever the browser sent | `workflow.submit` → `validation.validate_po` | 422 |
| – | Duplicate PO number | DB `UNIQUE(po_number)`, translated in `workflow._duplicate_error` | 409 |

### Why 404 (not 403) for someone else's PO

PO ids are sequential integers, so they're guessable. If creator2 asks for
`/api/pos/7` and gets **403**, they've learned "PO 7 exists and belongs to
someone else". With **404** the answer is identical to "there is no PO 7"
(`test_missing_and_forbidden_look_identical` checks the bodies match too).
The rule is implemented as a filter in the query itself
(`WHERE id = ? AND (created_by_id = me OR (i_am_approver AND status <> 'DRAFT'))`),
so there is no code path that loads the PO first and forgets to check.

We do return **403** when the user *can* see the PO but may not perform the
action (e.g. approver1 trying to edit a submitted PO, lead1 approving their
own). They already know the PO exists, so 403 leaks nothing and is clearer.

### Why drafts are hidden from approvers

A draft is the creator's work in progress, possibly half-typed. Approvers only
need what's been put in front of them. They can still see APPROVED and
REJECTED POs, for audit questions like "who rejected this and why?".

## 4. The state machine (`app/workflow.py`)

```
DRAFT --submit--> SUBMITTED --approve--> APPROVED (final)
                      |
                      +--reject(reason)--> REJECTED --edit + resubmit--> SUBMITTED
```

- Edit is allowed only in DRAFT and REJECTED. SUBMITTED and APPROVED are
  locked (409). After a rejection the creator fixes **the same PO**; there's
  no new upload.
- Submit from REJECTED is recorded as **RESUBMITTED**, and clears the
  previous rejection reason from the PO row (the reason stays in history).

### Atomic transitions (the "two clicks at once" problem)

Each transition is one conditional UPDATE:

```sql
UPDATE purchase_orders
   SET status = 'APPROVED', decided_by_id = :me, decided_at = now()
 WHERE id = :id AND status = 'SUBMITTED' AND created_by_id <> :me;
```

If two approvers click at the same moment, Postgres row-locks the PO for the
first UPDATE; the second waits, then re-evaluates the WHERE, finds
`status = 'APPROVED'`, and updates **0 rows**. The code sees `rowcount == 0`
and returns 409. `test_simultaneous_approvals_only_one_wins` fires 8 approvals
in parallel threads against real Postgres: exactly one 200, seven 409s, one
APPROVED entry in history.

The check-then-act alternative (`SELECT status`, `if status == SUBMITTED`,
`UPDATE`) has a gap between the read and the write where both requests can
pass the check. Putting the condition in the WHERE makes check and write a
single step.

The history row is inserted **in the same transaction** as the status change,
so you can never have a status change without its audit entry, or vice versa.

## 5. Action history (`po_events`)

- One row per CREATED, EDITED, SUBMITTED, RESUBMITTED, APPROVED, REJECTED:
  who (`actor_id`), what (`action`, `from_status → to_status`), when, and the
  remark / rejection reason.
- **When = database clock** (`DEFAULT now()`), not the browser's or even the app
  server's clock, so nobody can backdate an entry.
- **Append-only, enforced twice**:
  1. The API has no route that edits or deletes events
     (`test_no_api_route_changes_history`).
  2. A Postgres trigger raises an error on any UPDATE or DELETE on
     `po_events` (`app/init_db.py`), so even a bug in our own code or someone
     with a SQL console can't quietly rewrite history
     (`test_history_is_append_only_in_the_database`). Someone with full DB
     owner rights could drop the trigger; for real audit-grade guarantees
     you'd also restrict the app's DB role to INSERT/SELECT on that table and
     ship logs elsewhere.

## 6. Money, dates, duplicates

- **Money is integer paise** (`BigInteger`). `0.1 + 0.2 != 0.3` in floating
  point; integer paise add exactly. Parsing user input goes through
  `Decimal`, never `float`.
- **Dates are SQL `DATE`** (ISO `YYYY-MM-DD`), shown as `DD-MM-YYYY` in the UI.
- **Duplicates are stopped by the database**, not by an `if exists` check in
  Python. A pre-check has the same race as above: two uploads of the same PO
  at the same moment would both pass it. The UNIQUE constraint can't be raced.
  We normalise the number first (trim, uppercase, unify dashes) so
  `"po-2026-001 "` can't sneak past as a "different" value. The error says the
  number exists and nothing about whose PO it is.
- Blank PO numbers are stored as NULL, and SQL treats NULLs as distinct, so many
  unreadable-PDF drafts can exist before their numbers are typed in. Submit
  requires the number.

## 7. Upload journey and failure handling

`POST /api/pos/upload` (`workflow.create_from_upload`):

1. Size ≤ 5 MB and file starts with `%PDF-` (413 / 415). Damaged or encrypted
   PDF → 400 with the reason.
2. Extract (text layer; OCR if enabled). Unreadable → empty form + message,
   never garbage.
3. INSERT the DRAFT (and its CREATED event) **without committing**. A duplicate
   number fails here, before anything is stored.
4. Put the PDF in object storage under a random key `pos/<uuid>.pdf` (never
   the user's filename, so no path tricks or collisions).
5. COMMIT. If storage failed, roll back (no PO without its file, 503 + friendly
   message). If the commit fails after storing, delete the object (no orphan file).

Opening the PDF (`GET /api/pos/{id}/pdf`) applies the same visibility rule as
opening the PO, then redirects to a **signed URL valid for 5 minutes** on a
private bucket.

## 8. Errors and logs (`app/main.py`)

- Every request logs one line: UTC timestamp, request id, method, path, status,
  username, duration.
- Unhandled exceptions: full traceback goes to the log; the user sees
  "Something went wrong… (Reference: ab12cd34)". The reference is the request
  id, so a user's screenshot leads straight to the log line.
- `/health` runs `SELECT 1`; 200 only if the database answers, else 503.

## 9. Known limits / what I'd do next

- No login rate limiting or lockout yet (would add per-username + per-IP
  throttling).
- Schema is created with `create_all` + an idempotent trigger script; for a
  long-lived product I'd move to Alembic migrations.
- Every "Save draft" writes an EDITED event; a real product might store a
  field-level diff in the remark.
- Sequential integer ids (404 hides existence, but UUIDs would also hide volume).
