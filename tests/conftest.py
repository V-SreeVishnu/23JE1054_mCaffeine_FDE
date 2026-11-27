"""Test setup.

By default tests run on a throwaway SQLite file. Set TEST_DATABASE_URL to a
Postgres URL to run the same suite against Postgres (what production uses);
the concurrency test only runs there.
"""
import os
import tempfile

_tmp = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = os.getenv("TEST_DATABASE_URL", f"sqlite:///{_tmp}/test.db")
os.environ["STORAGE_BACKEND"] = "local"
os.environ["LOCAL_STORAGE_DIR"] = os.path.join(_tmp, "storage")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.auth import hash_password  # noqa: E402
from app.db import Base, SessionLocal, engine  # noqa: E402
from app.init_db import init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import User  # noqa: E402

PASSWORD = "test-password-123"
_HASH = hash_password(PASSWORD)  # hash once; bcrypt is deliberately slow

IS_POSTGRES = engine.dialect.name == "postgresql"


@pytest.fixture(autouse=True)
def fresh_db():
    Base.metadata.drop_all(engine)
    init_db(engine)
    db = SessionLocal()
    for username, c, a in [("creator1", True, False), ("creator2", True, False),
                           ("approver1", False, True), ("lead1", True, True)]:
        db.add(User(username=username, full_name=username, password_hash=_HASH,
                    is_creator=c, is_approver=a))
    db.commit()
    db.close()
    yield


def login(username: str) -> TestClient:
    c = TestClient(app)
    r = c.post("/api/auth/login", json={"username": username, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return c


@pytest.fixture
def users():
    return {u: login(u) for u in ("creator1", "creator2", "approver1", "lead1")}


VALID_PO = {
    "po_number": "PO-2026-001",
    "po_date": "15-11-2026",
    "vendor_name": "ABC Industries",
    "document_total": "₹1,24,500.00",
    "line_items": [
        {"sku": "MC-001", "description": "Body Wash 200ml", "quantity": "500",
         "unit_price": "120.00", "line_total": "60,000.00"},
        {"sku": "MC-014", "description": "Coffee Face Scrub 100g", "quantity": "300",
         "unit_price": "95.00", "line_total": "28,500.00"},
        {"sku": "HY-203", "description": "Sunscreen SPF50 50ml", "quantity": "200",
         "unit_price": "180.00", "line_total": "36,000.00"},
    ],
}


def make_po(client: TestClient, **overrides) -> dict:
    r = client.post("/api/pos", json={**VALID_PO, **overrides})
    assert r.status_code == 201, r.text
    return r.json()
