"""HTTP layer: routes, error handling, logging, health check.

Routes stay thin: they pick the right auth dependency, call app/workflow.py,
and shape JSON. Business rules do not live here.
"""
import logging
import sys
import time
import uuid
from pathlib import Path

from fastapi import Body, Depends, FastAPI, File, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select, text
from sqlalchemy.orm import Session, selectinload
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import config, workflow
from app.auth import authenticate, current_user, end_session, require_approver, require_creator, start_session
from app.db import get_db
from app.models import POEvent, PurchaseOrder, User
from app.storage import StorageError, get_storage
from app.workflow import WorkflowError

# ------------------------------------------------------------------ logging
# One line per event, with a UTC timestamp, to stdout: Render's log viewer
# picks it up as-is.
logging.basicConfig(
    level=config.LOG_LEVEL,
    stream=sys.stdout,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logging.Formatter.converter = time.gmtime
log = logging.getLogger("po.http")

app = FastAPI(title="PEP Brands PO Tool", docs_url="/api/docs", redoc_url=None)


@app.middleware("http")
async def request_log(request: Request, call_next):
    rid = uuid.uuid4().hex[:8]
    request.state.request_id = rid
    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        # Anything unhandled: full traceback to the log, a reference id to the user.
        log.exception("rid=%s unhandled error on %s %s", rid, request.method, request.url.path)
        response = JSONResponse(
            {"detail": f"Something went wrong on our side. Please try again. (Reference: {rid})"},
            status_code=500,
        )
    log.info("rid=%s %s %s -> %s user=%s %.0fms", rid, request.method, request.url.path,
             response.status_code, getattr(request.state, "username", "-"),
             (time.perf_counter() - start) * 1000)
    response.headers["X-Request-ID"] = rid
    return response


@app.exception_handler(WorkflowError)
async def workflow_error(request: Request, exc: WorkflowError):
    if exc.status_code >= 500:
        log.error("rid=%s %s", getattr(request.state, "request_id", "-"), exc.message)
    return JSONResponse({"detail": exc.message, "errors": exc.errors}, status_code=exc.status_code)


@app.exception_handler(RequestValidationError)
async def bad_request(request: Request, exc: RequestValidationError):
    # FastAPI's default echoes internals; give a short, human message instead.
    errors = [{"field": ".".join(str(p) for p in e["loc"][1:]), "message": e["msg"]} for e in exc.errors()]
    return JSONResponse({"detail": "The request was not valid.", "errors": errors}, status_code=422)


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException):
    return JSONResponse({"detail": exc.detail, "errors": []}, status_code=exc.status_code,
                        headers=getattr(exc, "headers", None))


# ------------------------------------------------------------------ health

@app.get("/health")
def health(db: Session = Depends(get_db)):
    """OK only when the app is up AND the database answers."""
    try:
        db.execute(text("SELECT 1"))
    except Exception as e:
        log.error("health check: database unreachable: %s", e.__class__.__name__)
        return JSONResponse({"status": "error", "database": "unreachable"}, status_code=503)
    return {"status": "ok", "database": "ok"}


# ------------------------------------------------------------------ auth

@app.post("/api/auth/login")
def login(response: Response, payload: dict = Body(...), db: Session = Depends(get_db)):
    user = authenticate(db, str(payload.get("username", "")), str(payload.get("password", "")))
    if user is None:
        log.warning("failed login for username=%r", str(payload.get("username", ""))[:64])
        return JSONResponse({"detail": "Wrong username or password.", "errors": []}, status_code=401)
    start_session(db, response, user)
    log.info("login user=%s", user.username)
    return user_json(user)


@app.post("/api/auth/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    end_session(db, request, response)
    return {"ok": True}


@app.get("/api/auth/me")
def me(user: User = Depends(current_user)):
    return user_json(user)


# ------------------------------------------------------------------ POs

@app.get("/api/pos")
def list_pos(status: str | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return [po_summary_json(po, user) for po in workflow.list_pos(db, user, status)]


@app.post("/api/pos", status_code=201)
def create_po(payload: dict = Body(...), user: User = Depends(require_creator), db: Session = Depends(get_db)):
    po = workflow.create_po(db, user, payload)
    db.commit()
    return po_detail_json(db, po.id, user)


@app.post("/api/pos/upload", status_code=201)
async def upload_po(file: UploadFile = File(...), user: User = Depends(require_creator),
                    db: Session = Depends(get_db)):
    content = await file.read(config.MAX_UPLOAD_BYTES + 1)
    po, extraction = workflow.create_from_upload(db, user, file.filename or "po.pdf", content)
    log.info("upload po_id=%s method=%s readable=%s", po.id, po.extraction_method, extraction.get("readable"))
    return po_detail_json(db, po.id, user)


@app.get("/api/pos/{po_id}")
def get_po(po_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return po_detail_json(db, po_id, user)


@app.put("/api/pos/{po_id}")
def edit_po(po_id: int, payload: dict = Body(...), user: User = Depends(require_creator),
            db: Session = Depends(get_db)):
    workflow.update_po(db, user, po_id, payload)
    return po_detail_json(db, po_id, user)


@app.post("/api/pos/{po_id}/submit")
def submit_po(po_id: int, payload: dict | None = Body(None), user: User = Depends(require_creator),
              db: Session = Depends(get_db)):
    workflow.submit(db, user, po_id, (payload or {}).get("remark"))
    return po_detail_json(db, po_id, user)


@app.post("/api/pos/{po_id}/approve")
def approve_po(po_id: int, payload: dict | None = Body(None), user: User = Depends(require_approver),
               db: Session = Depends(get_db)):
    workflow.decide(db, user, po_id, approve=True, reason=(payload or {}).get("remark"))
    return po_detail_json(db, po_id, user)


@app.post("/api/pos/{po_id}/reject")
def reject_po(po_id: int, payload: dict | None = Body(None), user: User = Depends(require_approver),
              db: Session = Depends(get_db)):
    workflow.decide(db, user, po_id, approve=False, reason=(payload or {}).get("reason"))
    return po_detail_json(db, po_id, user)


@app.get("/api/pos/{po_id}/pdf")
def get_pdf(po_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Same visibility rule as opening the PO, then a short-lived signed link."""
    po = workflow.get_visible_po(db, user, po_id)
    if not po.pdf_object_key:
        raise WorkflowError(404, "This PO has no PDF attached.")
    storage = get_storage()
    try:
        url = storage.signed_url(po.pdf_object_key, po.pdf_filename or "po.pdf")
        if url:
            return RedirectResponse(url, status_code=302)
        return Response(storage.get(po.pdf_object_key), media_type="application/pdf",
                        headers={"Content-Disposition": f'inline; filename="{po.pdf_filename}"'})
    except StorageError:
        log.exception("could not read PDF for po_id=%s", po_id)
        raise WorkflowError(503, "The PDF can't be opened right now. Please try again shortly.")


# ------------------------------------------------------------------ JSON shapes

def user_json(u: User) -> dict:
    return {"id": u.id, "username": u.username, "full_name": u.full_name, "roles": u.roles}


def po_summary_json(po: PurchaseOrder, user: User) -> dict:
    return {
        "id": po.id, "po_number": po.po_number,
        "po_date": po.po_date.isoformat() if po.po_date else None,
        "vendor_name": po.vendor_name, "document_total_paise": po.document_total_paise,
        "status": po.status.value, "created_by": po.created_by.full_name,
        "is_mine": po.created_by_id == user.id,
        "updated_at": po.updated_at.isoformat() if po.updated_at else None,
        **workflow.allowed_actions(po, user),
    }


def po_detail_json(db: Session, po_id: int, user: User) -> dict:
    db.expire_all()
    po = workflow.get_visible_po(db, user, po_id)
    events = db.scalars(select(POEvent).where(POEvent.po_id == po.id).order_by(POEvent.id)
                        .options(selectinload(POEvent.actor))).all()
    checks = workflow.run_checks(po)
    return {
        **po_summary_json(po, user),
        "extraction_method": po.extraction_method,
        "extraction_message": po.extraction_message,
        "has_pdf": bool(po.pdf_object_key), "pdf_filename": po.pdf_filename,
        "rejection_reason": po.rejection_reason,
        "decided_by": po.decided_by.full_name if po.decided_by else None,
        "decided_at": po.decided_at.isoformat() if po.decided_at else None,
        "line_items": [
            {"line_no": li.line_no, "sku": li.sku, "description": li.description,
             "quantity": format(li.quantity.normalize(), "f") if li.quantity is not None else None,
             "unit_price_paise": li.unit_price_paise, "line_total_paise": li.line_total_paise}
            for li in po.line_items
        ],
        "checks": checks["checks"], "errors": checks["errors"],
        "history": [
            {"action": e.action.value, "from_status": e.from_status, "to_status": e.to_status,
             "remark": e.remark, "by": e.actor.full_name, "by_username": e.actor.username,
             "at": e.created_at.isoformat()}
            for e in events
        ],
    }


# ------------------------------------------------------------------ frontend

STATIC = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html")
