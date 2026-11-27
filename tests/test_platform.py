"""Health check, upload journey, storage failures, friendly errors."""
from pathlib import Path

from app import storage as storage_mod
from app.db import get_db
from app.main import app
from app.storage import StorageError

SAMPLES = Path(__file__).parent / "fixtures"
MINI_PDF = (Path(__file__).parent / "fixtures" / "sample_1_digital.pdf").read_bytes()


def test_health_ok():
    from fastapi.testclient import TestClient
    r = TestClient(app).get("/health")
    assert r.status_code == 200 and r.json()["database"] == "ok"


def test_health_503_when_db_down():
    from fastapi.testclient import TestClient

    class DeadDB:
        def execute(self, *_):
            raise ConnectionError("db down")

    app.dependency_overrides[get_db] = lambda: DeadDB()
    try:
        r = TestClient(app).get("/health")
    finally:
        app.dependency_overrides.clear()
    assert r.status_code == 503 and r.json()["status"] == "error"


def test_upload_rejects_non_pdf_and_big_files(users):
    c = users["creator1"]
    assert c.post("/api/pos/upload", files={"file": ("x.pdf", b"hello", "application/pdf")}).status_code == 415
    big = b"%PDF-" + b"0" * (5 * 1024 * 1024 + 10)
    assert c.post("/api/pos/upload", files={"file": ("x.pdf", big, "application/pdf")}).status_code == 413


def test_damaged_pdf_is_400_with_reason(users):
    r = users["creator1"].post("/api/pos/upload",
                               files={"file": ("x.pdf", b"%PDF-1.4 broken", "application/pdf")})
    assert r.status_code == 400 and r.json()["detail"]


def test_approver_cannot_upload(users):
    r = users["approver1"].post("/api/pos/upload", files={"file": ("x.pdf", MINI_PDF, "application/pdf")})
    assert r.status_code == 403


def test_upload_stores_pdf_and_owner_can_open_it(users):
    c = users["creator1"]
    r = c.post("/api/pos/upload", files={"file": ("../../etc/passwd.pdf", MINI_PDF, "application/pdf")})
    assert r.status_code == 201, r.text
    po = r.json()
    assert po["status"] == "DRAFT" and po["has_pdf"]
    assert "/" not in po["pdf_filename"]
    pdf = c.get(f"/api/pos/{po['id']}/pdf")
    assert pdf.status_code == 200 and pdf.content == MINI_PDF
    assert users["creator2"].get(f"/api/pos/{po['id']}/pdf").status_code == 404
    assert po["history"][0]["action"] == "CREATED"


def test_storage_failure_leaves_no_half_created_po(users):
    class Broken:
        def put(self, *a, **k):
            raise StorageError("bucket unreachable")

    old = storage_mod.get_storage()
    storage_mod.set_storage(Broken())
    try:
        r = users["creator1"].post("/api/pos/upload", files={"file": ("a.pdf", MINI_PDF, "application/pdf")})
    finally:
        storage_mod.set_storage(old)
    assert r.status_code == 503
    assert "Traceback" not in r.text
    assert users["creator1"].get("/api/pos").json() == []


def test_unexpected_error_is_friendly(users, monkeypatch):
    from app import workflow

    def boom(*a, **k):
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(workflow, "list_pos", boom)
    r = users["creator1"].get("/api/pos")
    assert r.status_code == 500
    assert "secret internal detail" not in r.text and "Reference" in r.json()["detail"]


def test_sample_upload_and_resend_is_duplicate(users):
    """Runs extraction end-to-end once the extraction module exists."""
    import importlib.util
    import pytest
    if importlib.util.find_spec("app.extraction") is None or not SAMPLES.exists():
        pytest.skip("extraction module or samples not available")
    c = users["creator1"]
    s1 = c.post("/api/pos/upload", files={"file": ("s1.pdf", (SAMPLES / "sample_1_digital.pdf").read_bytes(), "application/pdf")})
    assert s1.status_code == 201, s1.text
    s3 = users["creator2"].post("/api/pos/upload", files={"file": ("s3.pdf", (SAMPLES / "sample_3_resent.pdf").read_bytes(), "application/pdf")})
    assert s3.status_code == 409 and "already exists" in s3.json()["detail"]
