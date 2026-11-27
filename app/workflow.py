"""The PO state machine and every PO-specific permission rule.

    DRAFT --submit--> SUBMITTED --approve--> APPROVED (final)
                          |
                          +--reject(reason)--> REJECTED --edit+resubmit--> SUBMITTED

Where each brief rule is enforced (all server-side; the UI only mirrors them):
  Rule 1 (401 without login)          app/auth.py  current_user
  Rule 2 (only Approvers decide)      app/auth.py  require_approver
  Rule 3 (never decide your own PO)   decide()     pre-check AND the UPDATE's WHERE
  Rule 4 (creators see/edit only own) get_visible_po() -> 404; edit/submit owner check -> 403
  Rule 5 (only SUBMITTED; no double)  decide()     conditional UPDATE -> 409
  Rule 6 (reject needs a reason)      decide()     -> 422
  Rule 7 (approvers see all, no edit) visible_clause(); update_po owner check

Concurrency: each transition is a single conditional UPDATE
(`... WHERE id = ? AND status = 'SUBMITTED' AND created_by_id <> ?`). Two
simultaneous approvals both run it, the database serialises them, the first
changes 1 row, the second changes 0 rows and gets 409. The history entry is
written in the same transaction, so a status change and its audit row are
committed together or not at all.
"""
import hashlib
import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from sqlalchemy import Select, and_, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app import config, validation
from app.models import LineItem, POAction, POEvent, POStatus, PurchaseOrder, User
from app.storage import StorageError, get_storage

log = logging.getLogger("po.workflow")

EDITABLE = (POStatus.DRAFT, POStatus.REJECTED)

_CREATED_HOW = {
    "manual": "Created by hand",
    "text_layer": "Created from uploaded PDF (read from text layer)",
    "ocr": "Created from uploaded PDF (read with OCR)",
    "unreadable": "Created from uploaded PDF (not readable; entered by hand)",
}


@dataclass
class WorkflowError(Exception):
    """Raised by this module; app/main.py turns it into a JSON response."""

    status_code: int
    message: str
    errors: list = field(default_factory=list)


# ---------------------------------------------------------------- visibility

def visible_clause(user: User):
    """Which POs a user may see at all.

    - Everyone sees the POs they created (any status).
    - Approvers also see every other creator's PO once it has left DRAFT.
      Drafts are private working copies.
    """
    own = PurchaseOrder.created_by_id == user.id
    if user.is_approver:
        return or_(own, PurchaseOrder.status != POStatus.DRAFT)
    return own


def get_visible_po(db: Session, user: User, po_id: int, *, for_update: bool = False) -> PurchaseOrder:
    """Rule 4: opening a PO you may not see returns 404, not 403.

    404 is the same answer as "no such PO", so a creator probing IDs learns
    nothing about which IDs exist or who owns them.
    """
    q: Select = (
        select(PurchaseOrder)
        .where(PurchaseOrder.id == po_id, visible_clause(user))
        .options(selectinload(PurchaseOrder.line_items))
    )
    if for_update:
        q = q.with_for_update()  # row lock on Postgres; no-op on SQLite
    po = db.scalar(q)
    if po is None:
        raise WorkflowError(404, "PO not found.")
    return po


def list_pos(db: Session, user: User, status: str | None = None) -> list[PurchaseOrder]:
    q = select(PurchaseOrder).where(visible_clause(user)).order_by(PurchaseOrder.id.desc())
    if status:
        try:
            q = q.where(PurchaseOrder.status == POStatus(status.upper()))
        except ValueError:
            raise WorkflowError(422, f"Unknown status '{status}'.")
    return list(db.scalars(q))


# ---------------------------------------------------------------- helpers

def normalise_po_number(value) -> str | None:
    """Canonical form (trim, uppercase, unify dashes) so 'po-2026-001 ' cannot
    dodge the unique constraint as a 'different' number. Blank -> NULL."""
    return validation.normalize_po_number(value) or None


def _is_po_number_conflict(e: IntegrityError) -> bool:
    return "po_number" in str(e.orig).lower()


def _duplicate_error(po_number: str | None) -> WorkflowError:
    # Brief: say the number exists, never whose PO it is or what it contains.
    return WorkflowError(409, f"PO number {po_number} already exists.",
                         [{"field": "po_number", "message": "This PO number already exists."}])


def _event(db: Session, po: PurchaseOrder, actor: User, action: POAction,
           from_status: POStatus | None, to_status: POStatus, remark: str | None = None) -> None:
    db.add(POEvent(po_id=po.id, actor_id=actor.id, action=action,
                   from_status=from_status.value if from_status else None,
                   to_status=to_status.value, remark=remark))


def po_as_check_dict(po: PurchaseOrder) -> dict:
    return {
        "po_number": po.po_number,
        "po_date": po.po_date.isoformat() if po.po_date else None,
        "vendor_name": po.vendor_name,
        "document_total_paise": po.document_total_paise,
        "line_items": [
            {"sku": li.sku, "description": li.description, "quantity": li.quantity,
             "unit_price_paise": li.unit_price_paise, "line_total_paise": li.line_total_paise}
            for li in po.line_items
        ],
    }


def run_checks(po: PurchaseOrder) -> dict:
    return validation.validate_po(po_as_check_dict(po))


# ---------------------------------------------------------------- field input

def _parse_fields(data: dict) -> tuple[dict, list]:
    """Turn what the user typed into typed values, collecting field errors.

    Garbage that cannot be stored at all (e.g. 'abc' as a price) is refused
    with 422 and the field name. Values that are well-formed but wrong
    (totals that don't add up) are saved and flagged by run_checks; they only
    block submission.
    """
    out, errors = {}, []

    if "po_number" in data:
        out["po_number"] = normalise_po_number(data["po_number"])
    if "vendor_name" in data:
        out["vendor_name"] = (str(data["vendor_name"]).strip() or None) if data["vendor_name"] is not None else None
    if "po_date" in data:
        try:
            iso = validation.parse_date(data["po_date"])
            out["po_date"] = date.fromisoformat(iso) if iso else None
        except (ValueError, TypeError):
            errors.append({"field": "po_date", "message": "Enter the date as DD-MM-YYYY."})
    if "document_total" in data:
        try:
            out["document_total_paise"] = validation.parse_money(data["document_total"])
        except (ValueError, TypeError):
            errors.append({"field": "document_total_paise", "message": "Enter a valid amount."})

    if "line_items" in data:
        items = []
        for i, raw in enumerate(data["line_items"] or []):
            li = {"sku": (str(raw.get("sku") or "").strip() or None),
                  "description": (str(raw.get("description") or "").strip() or None)}
            q = raw.get("quantity")
            try:
                # parse_quantity refuses NaN, Infinity, 1e5 and >3 decimals
                li["quantity"] = validation.parse_quantity(q) if q not in (None, "") else None
            except (ValueError, TypeError, InvalidOperation):
                errors.append({"field": f"line_items[{i}].quantity", "message": "Enter a number."})
            for src, dst in (("unit_price", "unit_price_paise"), ("line_total", "line_total_paise")):
                try:
                    li[dst] = validation.parse_money(raw.get(src))
                except (ValueError, TypeError):
                    errors.append({"field": f"line_items[{i}].{dst}", "message": "Enter a valid amount."})
            items.append(li)
        out["line_items"] = items
    return out, errors


def _apply_fields(po: PurchaseOrder, fields: dict) -> None:
    for k in ("po_number", "po_date", "vendor_name", "document_total_paise"):
        if k in fields:
            setattr(po, k, fields[k])
    if "line_items" in fields:
        po.line_items.clear()
        for n, li in enumerate(fields["line_items"], start=1):
            po.line_items.append(LineItem(line_no=n, **li))


# ---------------------------------------------------------------- create / edit

def create_po(db: Session, user: User, data: dict, *, extraction_method: str = "manual",
              extraction_message: str | None = None, pdf: dict | None = None) -> PurchaseOrder:
    """Create a DRAFT owned by `user` (caller already checked is_creator)."""
    fields, errors = _parse_fields(data)
    if errors:
        raise WorkflowError(422, "Some fields need fixing.", errors)

    po = PurchaseOrder(status=POStatus.DRAFT, created_by_id=user.id,
                       extraction_method=extraction_method, extraction_message=extraction_message)
    _apply_fields(po, fields)
    if pdf:
        for k, v in pdf.items():
            setattr(po, k, v)
    db.add(po)
    try:
        db.flush()  # INSERT now so the unique constraint is checked before we touch storage
    except IntegrityError as e:
        db.rollback()
        if _is_po_number_conflict(e):
            raise _duplicate_error(fields.get("po_number"))
        raise
    _event(db, po, user, POAction.CREATED, None, POStatus.DRAFT, remark=_CREATED_HOW.get(extraction_method))
    return po  # caller commits


def update_po(db: Session, user: User, po_id: int, data: dict) -> PurchaseOrder:
    """Rule 4 + Rule 7: only the PO's creator edits, and only while DRAFT/REJECTED."""
    po = get_visible_po(db, user, po_id, for_update=True)
    if po.created_by_id != user.id:
        raise WorkflowError(403, "Only the PO's creator can edit it. Approvers cannot change PO contents.")
    if po.status not in EDITABLE:
        raise WorkflowError(409, f"This PO is {po.status.value} and locked for editing.")
    fields, errors = _parse_fields(data)
    if errors:
        raise WorkflowError(422, "Some fields need fixing.", errors)
    _apply_fields(po, fields)
    try:
        db.flush()
    except IntegrityError as e:
        db.rollback()
        if _is_po_number_conflict(e):
            raise _duplicate_error(fields.get("po_number"))
        raise
    _event(db, po, user, POAction.EDITED, po.status, po.status)
    db.commit()
    return po


def create_from_upload(db: Session, user: User, filename: str, content: bytes) -> tuple[PurchaseOrder, dict]:
    """Upload journey: validate file -> extract -> INSERT (duplicate check) ->
    store PDF -> COMMIT. If storage fails we roll back; if the commit fails
    after storing, we delete the object so no orphan file is left behind."""
    if len(content) > config.MAX_UPLOAD_BYTES:
        raise WorkflowError(413, "The PDF is larger than 5 MB.")
    if not content.startswith(b"%PDF-"):
        raise WorkflowError(415, "That file is not a PDF.")

    extraction = _extract(content)
    data = {
        "po_number": extraction.get("po_number"),
        "po_date": extraction.get("po_date"),
        "vendor_name": extraction.get("vendor_name"),
        "document_total": _paise_to_str(extraction.get("document_total_paise")),
        "line_items": [
            {"sku": li.get("sku"), "description": li.get("description"),
             "quantity": li.get("quantity"),
             "unit_price": _paise_to_str(li.get("unit_price_paise")),
             "line_total": _paise_to_str(li.get("line_total_paise"))}
            for li in extraction.get("line_items") or []
        ],
    }
    if not extraction.get("readable", False):
        data = {}  # never fill the form with garbage

    key = f"pos/{uuid.uuid4()}.pdf"  # never the user's filename: no path tricks, no collisions
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", filename or "po.pdf")[:120] or "po.pdf"
    pdf_meta = {"pdf_object_key": key, "pdf_filename": safe_name,
                "pdf_sha256": hashlib.sha256(content).hexdigest(), "pdf_size_bytes": len(content)}

    try:
        po = create_po(db, user, data,
                       extraction_method=extraction.get("extraction_method", "unreadable"),
                       extraction_message=_extraction_note(extraction), pdf=pdf_meta)
    except WorkflowError as e:
        if e.status_code == 422:  # extracted values unparseable: fall back to manual entry
            po = create_po(db, user, {}, extraction_method="unreadable",
                           extraction_message="Some values could not be read. Please enter the details by hand.",
                           pdf=pdf_meta)
        else:
            raise

    storage = get_storage()
    try:
        storage.put(key, content, "application/pdf")
    except StorageError:
        db.rollback()
        log.exception("PDF upload to storage failed for user=%s", user.username)
        raise WorkflowError(503, "We couldn't save the PDF right now. Please try again in a minute.")
    try:
        db.commit()
    except Exception:
        db.rollback()
        storage.delete(key)
        raise
    return po, extraction


def _extraction_note(extraction: dict) -> str | None:
    parts = [extraction.get("message")] + list(extraction.get("warnings") or [])
    return " ".join(p for p in parts if p) or None


def _paise_to_str(p):
    return None if p is None else f"{Decimal(p) / 100:.2f}"


def _extract(content: bytes) -> dict:
    from app.extraction import UploadError, extract_po
    try:
        return extract_po(content)
    except UploadError as e:  # damaged / encrypted / empty PDF: tell the user why
        raise WorkflowError(400, str(e))
    except Exception:
        log.exception("extraction crashed")
        return {"readable": False, "extraction_method": "unreadable",
                "message": "This PDF can't be read automatically. Please enter the details by hand."}


# ---------------------------------------------------------------- transitions

def submit(db: Session, user: User, po_id: int, remark: str | None = None) -> PurchaseOrder:
    """DRAFT -> SUBMITTED, or REJECTED -> SUBMITTED (a resubmission)."""
    po = get_visible_po(db, user, po_id, for_update=True)
    if po.created_by_id != user.id:
        raise WorkflowError(403, "Only the PO's creator can submit it.")
    if po.status not in EDITABLE:
        raise WorkflowError(409, f"This PO is already {po.status.value}.")

    # Checks run again here, on what is stored, whatever the browser showed.
    result = run_checks(po)
    if result["errors"]:
        raise WorkflowError(422, "Fix the highlighted fields before submitting.", result["errors"])

    from_status = po.status
    res = db.execute(
        update(PurchaseOrder)
        .where(PurchaseOrder.id == po.id,
               PurchaseOrder.created_by_id == user.id,
               PurchaseOrder.status == from_status)
        .values(status=POStatus.SUBMITTED, decided_by_id=None, decided_at=None, rejection_reason=None)
        .execution_options(synchronize_session=False)
    )
    if res.rowcount != 1:
        db.rollback()
        raise WorkflowError(409, "This PO changed while you were submitting it. Refresh and try again.")
    action = POAction.RESUBMITTED if from_status == POStatus.REJECTED else POAction.SUBMITTED
    _event(db, po, user, action, from_status, POStatus.SUBMITTED, (remark or "").strip() or None)
    db.commit()
    db.refresh(po)
    return po


def decide(db: Session, user: User, po_id: int, approve: bool, reason: str | None = None) -> PurchaseOrder:
    """SUBMITTED -> APPROVED / REJECTED. Caller already checked is_approver (rule 2)."""
    reason = (reason or "").strip()
    if not approve and not reason:
        raise WorkflowError(422, "A reason is required to reject a PO.",
                            [{"field": "reason", "message": "Please give a reason."}])

    po = get_visible_po(db, user, po_id)
    if po.created_by_id == user.id:  # rule 3: whatever roles you hold
        raise WorkflowError(403, "You cannot approve or reject a PO you created.")

    new_status = POStatus.APPROVED if approve else POStatus.REJECTED
    # Rule 3 and 5 are ALSO in the WHERE clause: the check and the change are
    # one atomic statement, so nothing can slip in between them.
    res = db.execute(
        update(PurchaseOrder)
        .where(PurchaseOrder.id == po.id,
               PurchaseOrder.status == POStatus.SUBMITTED,
               PurchaseOrder.created_by_id != user.id)
        .values(status=new_status, decided_by_id=user.id,
                decided_at=_now(), rejection_reason=None if approve else reason)
        .execution_options(synchronize_session=False)
    )
    if res.rowcount != 1:
        db.rollback()
        current = db.scalar(select(PurchaseOrder.status).where(PurchaseOrder.id == po.id))
        raise WorkflowError(409, f"Only a SUBMITTED PO can be approved or rejected. This one is {current.value}.")
    _event(db, po, user, POAction.APPROVED if approve else POAction.REJECTED,
           POStatus.SUBMITTED, new_status, reason or None)
    db.commit()
    db.refresh(po)
    return po


def _now():
    from sqlalchemy import func
    return func.now()  # database clock, same source as po_events.created_at


def allowed_actions(po: PurchaseOrder, user: User) -> dict:
    """What the UI should offer. Purely cosmetic: every action re-checks on the server."""
    own = po.created_by_id == user.id
    return {
        "can_edit": own and po.status in EDITABLE,
        "can_submit": own and po.status in EDITABLE,
        "can_decide": user.is_approver and not own and po.status == POStatus.SUBMITTED,
    }
