"""Every rule in section 3 of the brief, exercised through the HTTP API
(the same way curl or Postman would hit it)."""
import threading

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db import engine
from app.main import app
from tests.conftest import IS_POSTGRES, VALID_PO, login, make_po


# ---------------------------------------------------------------- Rule 1: 401

@pytest.mark.parametrize("method,path", [
    ("get", "/api/pos"), ("post", "/api/pos"), ("get", "/api/pos/1"), ("put", "/api/pos/1"),
    ("post", "/api/pos/1/submit"), ("post", "/api/pos/1/approve"), ("post", "/api/pos/1/reject"),
    ("get", "/api/pos/1/pdf"), ("get", "/api/auth/me"),
])
def test_no_login_is_401(method, path):
    r = getattr(TestClient(app), method)(path, **({"json": {}} if method in ("post", "put") else {}))
    assert r.status_code == 401


def test_bad_password_and_unknown_user_look_the_same():
    c = TestClient(app)
    a = c.post("/api/auth/login", json={"username": "creator1", "password": "nope"})
    b = c.post("/api/auth/login", json={"username": "ghost", "password": "nope"})
    assert a.status_code == b.status_code == 401
    assert a.json()["detail"] == b.json()["detail"]


def test_forged_cookie_is_401():
    c = TestClient(app, cookies={"po_session": "made-up-token"})
    assert c.get("/api/pos").status_code == 401


def test_logout_revokes_session():
    c = login("creator1")
    token = c.cookies.get("po_session")
    assert c.post("/api/auth/logout").status_code == 200
    replay = TestClient(app, cookies={"po_session": token})
    assert replay.get("/api/pos").status_code == 401


def test_password_is_hashed_not_stored():
    with engine.connect() as conn:
        h = conn.execute(text("SELECT password_hash FROM users WHERE username='creator1'")).scalar()
    assert h.startswith("$2b$") and "test-password" not in h


# ---------------------------------------------------------------- Rule 2: approvers only

def test_creator_cannot_approve_or_reject(users):
    po = make_po(users["creator1"])
    users["creator1"].post(f"/api/pos/{po['id']}/submit")
    assert users["creator2"].post(f"/api/pos/{po['id']}/approve").status_code == 403
    assert users["creator2"].post(f"/api/pos/{po['id']}/reject", json={"reason": "x"}).status_code == 403


def test_approver_cannot_create(users):
    assert users["approver1"].post("/api/pos", json=VALID_PO).status_code == 403


# ---------------------------------------------------------------- Rule 3: never your own

def test_lead_cannot_approve_own_po(users):
    lead = users["lead1"]
    po = make_po(lead)
    assert lead.post(f"/api/pos/{po['id']}/submit").status_code == 200
    r = lead.post(f"/api/pos/{po['id']}/approve")
    assert r.status_code == 403
    assert lead.post(f"/api/pos/{po['id']}/reject", json={"reason": "x"}).status_code == 403
    assert lead.get(f"/api/pos/{po['id']}").json()["status"] == "SUBMITTED"
    # ...but another approver can
    assert users["approver1"].post(f"/api/pos/{po['id']}/approve").status_code == 200


def test_lead_can_approve_someone_elses_po(users):
    po = make_po(users["creator1"])
    users["creator1"].post(f"/api/pos/{po['id']}/submit")
    r = users["lead1"].post(f"/api/pos/{po['id']}/approve")
    assert r.status_code == 200 and r.json()["status"] == "APPROVED"


# ---------------------------------------------------------------- Rule 4: own data only

def test_creators_cannot_see_each_others_pos(users):
    po = make_po(users["creator1"])
    assert users["creator2"].get(f"/api/pos/{po['id']}").status_code == 404
    assert users["creator2"].put(f"/api/pos/{po['id']}", json={"vendor_name": "x"}).status_code == 404
    assert users["creator2"].post(f"/api/pos/{po['id']}/submit").status_code == 404
    assert users["creator2"].get(f"/api/pos/{po['id']}/pdf").status_code == 404
    assert users["creator2"].get("/api/pos").json() == []
    # still hidden after submission
    users["creator1"].post(f"/api/pos/{po['id']}/submit")
    assert users["creator2"].get(f"/api/pos/{po['id']}").status_code == 404


def test_missing_and_forbidden_look_identical(users):
    po = make_po(users["creator1"])
    hidden = users["creator2"].get(f"/api/pos/{po['id']}")
    missing = users["creator2"].get("/api/pos/999999")
    assert hidden.status_code == missing.status_code == 404
    assert hidden.json() == missing.json()


def test_cannot_edit_submitted_or_approved(users):
    c = users["creator1"]
    po = make_po(c)
    c.post(f"/api/pos/{po['id']}/submit")
    assert c.put(f"/api/pos/{po['id']}", json={"vendor_name": "Changed"}).status_code == 409
    users["approver1"].post(f"/api/pos/{po['id']}/approve")
    assert c.put(f"/api/pos/{po['id']}", json={"vendor_name": "Changed"}).status_code == 409
    assert c.get(f"/api/pos/{po['id']}").json()["vendor_name"] == "ABC Industries"


# ---------------------------------------------------------------- Rule 5: only SUBMITTED, once

def test_cannot_approve_draft(users):
    po = make_po(users["creator1"])
    # approvers can't even see drafts
    assert users["approver1"].post(f"/api/pos/{po['id']}/approve").status_code == 404


def test_second_approve_is_409(users):
    po = make_po(users["creator1"])
    users["creator1"].post(f"/api/pos/{po['id']}/submit")
    assert users["approver1"].post(f"/api/pos/{po['id']}/approve").status_code == 200
    assert users["approver1"].post(f"/api/pos/{po['id']}/approve").status_code == 409
    assert users["lead1"].post(f"/api/pos/{po['id']}/reject", json={"reason": "late"}).status_code == 409


@pytest.mark.skipif(not IS_POSTGRES, reason="needs real concurrent transactions")
def test_simultaneous_approvals_only_one_wins(users):
    po = make_po(users["creator1"])
    users["creator1"].post(f"/api/pos/{po['id']}/submit")
    clients = [login("approver1") for _ in range(4)] + [login("lead1") for _ in range(4)]
    results, barrier = [], threading.Barrier(len(clients))

    def go(c):
        barrier.wait()
        results.append(c.post(f"/api/pos/{po['id']}/approve").status_code)

    threads = [threading.Thread(target=go, args=(c,)) for c in clients]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == [200] + [409] * 7
    history = users["creator1"].get(f"/api/pos/{po['id']}").json()["history"]
    assert [h["action"] for h in history].count("APPROVED") == 1


# ---------------------------------------------------------------- Rule 6: reason required

@pytest.mark.parametrize("body", [None, {}, {"reason": ""}, {"reason": "   "}])
def test_reject_needs_reason(users, body):
    po = make_po(users["creator1"])
    users["creator1"].post(f"/api/pos/{po['id']}/submit")
    r = users["approver1"].post(f"/api/pos/{po['id']}/reject", json=body)
    assert r.status_code == 422
    assert users["approver1"].get(f"/api/pos/{po['id']}").json()["status"] == "SUBMITTED"


# ---------------------------------------------------------------- Rule 7: approvers view all, edit none

def test_approver_sees_submitted_from_all_creators_but_not_drafts(users):
    a = make_po(users["creator1"])
    b = make_po(users["creator2"], po_number="PO-2026-002")
    make_po(users["creator2"], po_number="PO-2026-003")  # stays DRAFT
    users["creator1"].post(f"/api/pos/{a['id']}/submit")
    users["creator2"].post(f"/api/pos/{b['id']}/submit")
    queue = users["approver1"].get("/api/pos?status=SUBMITTED").json()
    assert {p["po_number"] for p in queue} == {"PO-2026-001", "PO-2026-002"}
    assert {p["po_number"] for p in users["approver1"].get("/api/pos").json()} == {"PO-2026-001", "PO-2026-002"}


def test_approver_cannot_edit(users):
    po = make_po(users["creator1"])
    users["creator1"].post(f"/api/pos/{po['id']}/submit")
    assert users["approver1"].put(f"/api/pos/{po['id']}", json={"vendor_name": "x"}).status_code == 403
    # lead1 holds Creator too, but it's not their PO
    assert users["lead1"].put(f"/api/pos/{po['id']}", json={"vendor_name": "x"}).status_code == 403


# ---------------------------------------------------------------- full flow + history

def test_reject_edit_resubmit_approve_with_history(users):
    c, a = users["creator1"], users["approver1"]
    po = make_po(c, document_total="1,42,500.00")  # printed total wrong
    pid = po["id"]

    r = c.post(f"/api/pos/{pid}/submit")
    assert r.status_code == 422  # maths check blocks submit
    assert any(e["field"] == "document_total_paise" for e in r.json()["errors"])

    c.put(f"/api/pos/{pid}", json={"document_total": "124500"})
    assert c.post(f"/api/pos/{pid}/submit").status_code == 200

    r = a.post(f"/api/pos/{pid}/reject", json={"reason": "Rate for MC-014 should be 90"})
    assert r.status_code == 200 and r.json()["rejection_reason"] == "Rate for MC-014 should be 90"

    lines = r.json()["line_items"]
    lines[1]["unit_price"], lines[1]["line_total"] = "90", "27000"
    payload = [{"sku": li["sku"], "description": li["description"], "quantity": li["quantity"],
                "unit_price": li.get("unit_price", li["unit_price_paise"] / 100),
                "line_total": li.get("line_total", li["line_total_paise"] / 100)} for li in lines]
    assert c.put(f"/api/pos/{pid}", json={"line_items": payload, "document_total": "123000"}).status_code == 200
    r = c.post(f"/api/pos/{pid}/submit")
    assert r.status_code == 200 and r.json()["status"] == "SUBMITTED"
    assert r.json()["rejection_reason"] is None

    r = a.post(f"/api/pos/{pid}/approve")
    assert r.json()["status"] == "APPROVED" and r.json()["decided_by"] == "approver1"

    hist = r.json()["history"]
    decisions = [(h["action"], h["by_username"]) for h in hist if h["action"] not in ("CREATED", "EDITED")]
    assert decisions == [("SUBMITTED", "creator1"), ("REJECTED", "approver1"),
                         ("RESUBMITTED", "creator1"), ("APPROVED", "approver1")]
    rej = next(h for h in hist if h["action"] == "REJECTED")
    assert rej["remark"] == "Rate for MC-014 should be 90" and rej["at"]

    # APPROVED is final
    assert c.post(f"/api/pos/{pid}/submit").status_code == 409


def test_history_is_append_only_in_the_database(users):
    po = make_po(users["creator1"])
    with pytest.raises(Exception):
        with engine.begin() as conn:
            conn.execute(text("UPDATE po_events SET remark='tampered' WHERE po_id=:i"), {"i": po["id"]})
    with pytest.raises(Exception):
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM po_events WHERE po_id=:i"), {"i": po["id"]})


def test_no_api_route_changes_history():
    paths = {r.path for r in app.routes}
    assert not any("event" in p or "history" in p for p in paths)


# ---------------------------------------------------------------- duplicates

def test_duplicate_po_number_blocked_any_creator_any_status(users):
    make_po(users["creator1"])
    r = users["creator2"].post("/api/pos", json={**VALID_PO, "po_number": "  po-2026-001 "})
    assert r.status_code == 409
    assert "already exists" in r.json()["detail"]
    assert "creator1" not in r.text and "ABC" not in r.text  # no leak of whose / what


def test_duplicate_via_edit_blocked(users):
    make_po(users["creator1"])
    other = make_po(users["creator1"], po_number="PO-2026-009")
    r = users["creator1"].put(f"/api/pos/{other['id']}", json={"po_number": "PO-2026-001"})
    assert r.status_code == 409


def test_garbage_numbers_rejected_with_field(users):
    r = users["creator1"].post("/api/pos", json={**VALID_PO, "document_total": "lots"})
    assert r.status_code == 422
    assert r.json()["errors"][0]["field"] == "document_total_paise"


def test_submit_requires_required_fields(users):
    po = make_po(users["creator1"], vendor_name="", line_items=[])
    r = users["creator1"].post(f"/api/pos/{po['id']}/submit")
    assert r.status_code == 422
    assert "vendor_name" in {e["field"] for e in r.json()["errors"]}
