from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from data.demo_seed import seed_demo_data
from database import Base, SessionLocal, create_db_engine, get_db
from ingestion_service import execute_import_dataset
from main import app
from models import Customer, Invoice, MemorySyncRecord


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'test_ingest.db').as_posix()}")
    monkeypatch.setenv("DEMO_MODE", "false")
    monkeypatch.setenv("GROQ_API_KEY", "")
    monkeypatch.setenv("GROQ_MODEL", "")
    monkeypatch.setenv("HINDSIGHT_API_KEY", "")

    engine = create_db_engine(f"sqlite:///{(tmp_path / 'test_ingest.db').as_posix()}")
    TestingSession = SessionLocal
    TestingSession.configure(bind=engine)
    Base.metadata.create_all(bind=engine)

    db = TestingSession()
    try:
        seed_demo_data(db)
        db.commit()
    finally:
        db.close()

    def override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as c:
        yield c, TestingSession
    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def _login(c: TestClient, email: str = "owner@northstar.demo", password: str = "WasoolDemo@123"):
    r = c.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200
    return r


def test_valid_csv_import_and_dashboard_reflection(client):
    c, _ = client
    _login(c)

    csv_data = (
        "record_type,name,external_ref,direction,invoice_number,issue_date,due_date,currency,total_amount,customer_ref,item_description,charge_type\n"
        "customer,Delta Traders,CUST-DELTA,,,,,,,,,\n"
        "invoice,,,RECEIVABLE,INV-DELTA-001,2026-03-01,2026-03-15,INR,1500.50,CUST-DELTA,Consulting goods,NORMAL\n"
    )
    res = c.post("/api/imports", files={"file": ("march_data.csv", csv_data.encode("utf-8"), "text/csv")})
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "completed"
    assert body["total_received"] == 2
    assert body["inserted"] == 2
    assert body["rejected"] == 0

    customers = c.get("/api/customers").json()
    assert any(x["external_ref"] == "CUST-DELTA" for x in customers)
    invoices = c.get("/api/invoices").json()
    inv = next(x for x in invoices if x["invoice_number"] == "INV-DELTA-001")
    assert inv["total_paise"] == 150050

    batches = c.get("/api/imports").json()
    assert len(batches) == 1
    assert batches[0]["id"] == body["batch_id"]


def test_valid_json_import_and_validate_preview(client):
    c, _ = client
    _login(c)

    payload = {
        "suppliers": [
            {"name": "Omega Logistics", "external_ref": "SUP-OMEGA", "email": "ap@omega.test"}
        ],
        "invoices": [
            {
                "direction": "PAYABLE",
                "supplier_ref": "SUP-OMEGA",
                "invoice_number": "OMG-901",
                "issue_date": "2026-04-01",
                "due_date": "2026-04-20",
                "currency": "INR",
                "total_paise": 250000,
                "items": [
                    {
                        "description": "Unexplained handling fee",
                        "quantity": 1,
                        "actual_unit_price_paise": 250000,
                        "line_total_paise": 250000,
                        "charge_type": "SERVICE_FEE",
                        "is_discrepancy_flag": True,
                    }
                ],
            }
        ],
    }
    raw = json.dumps(payload).encode("utf-8")
    prev = c.post("/api/imports/validate", files={"file": ("omega.json", raw, "application/json")})
    assert prev.status_code == 200
    assert prev.json()["inserted"] == 2

    # Validate must not insert into DB
    assert not any(s["external_ref"] == "SUP-OMEGA" for s in c.get("/api/suppliers").json())

    res = c.post("/api/imports", files={"file": ("omega.json", raw, "application/json")})
    assert res.status_code == 200
    assert res.json()["inserted"] == 2
    assert any(s["external_ref"] == "SUP-OMEGA" for s in c.get("/api/suppliers").json())


def test_malformed_csv_and_json_rejected(client):
    c, _ = client
    _login(c)

    bad_csv = b"record_type,name\ncustomer,OnlyTwoCols,ExtraCol\n"
    r1 = c.post("/api/imports", files={"file": ("bad.csv", bad_csv, "text/csv")})
    assert r1.status_code == 400

    bad_json = b'{"records": [{"name": "Broken"'
    r2 = c.post("/api/imports", files={"file": ("bad.json", bad_json, "application/json")})
    assert r2.status_code == 400

    bad_ext = c.post("/api/imports", files={"file": ("notes.txt", b"hello", "text/plain")})
    assert bad_ext.status_code == 400


def test_validation_missing_fields_currency_invalid_dates_and_amounts(client):
    c, _ = client
    _login(c)

    records = [
        # Missing currency
        {"record_type": "invoice", "direction": "RECEIVABLE", "customer_ref": "CUST-A", "invoice_number": "BAD-1", "issue_date": "2026-01-01", "due_date": "2026-01-10", "total_paise": 1000},
        # Unsupported currency
        {"record_type": "invoice", "direction": "RECEIVABLE", "customer_ref": "CUST-A", "invoice_number": "BAD-2", "issue_date": "2026-01-01", "due_date": "2026-01-10", "currency": "USD", "total_paise": 1000},
        # Ambiguous date format
        {"record_type": "invoice", "direction": "RECEIVABLE", "customer_ref": "CUST-A", "invoice_number": "BAD-3", "issue_date": "01/02/2026", "due_date": "2026-01-10", "currency": "INR", "total_paise": 1000},
        # Due date before issue date
        {"record_type": "invoice", "direction": "RECEIVABLE", "customer_ref": "CUST-A", "invoice_number": "BAD-4", "issue_date": "2026-02-10", "due_date": "2026-02-01", "currency": "INR", "total_paise": 1000},
        # Negative amount
        {"record_type": "payment", "direction": "RECEIVED", "customer_ref": "CUST-A", "payment_date": "2026-02-10", "currency": "INR", "amount": "-50.00"},
        # >2 decimal places
        {"record_type": "payment", "direction": "RECEIVED", "customer_ref": "CUST-A", "payment_date": "2026-02-10", "currency": "INR", "amount": "10.123"},
    ]
    res = c.post("/api/imports", files={"file": ("invalid.json", json.dumps({"records": records}).encode(), "application/json")})
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "failed"
    assert body["inserted"] == 0
    assert body["rejected"] == len(records)


def test_idempotency_repeated_and_different_filenames_and_conflicts(client):
    c, _ = client
    _login(c)

    rec = {
        "records": [
            {"record_type": "invoice", "direction": "RECEIVABLE", "customer_ref": "CUST-A", "invoice_number": "IDEM-100", "issue_date": "2026-05-01", "due_date": "2026-05-15", "currency": "INR", "total_paise": 90000},
            # Intra-batch duplicate
            {"record_type": "invoice", "direction": "RECEIVABLE", "customer_ref": "CUST-A", "invoice_number": "IDEM-100", "issue_date": "2026-05-01", "due_date": "2026-05-15", "currency": "INR", "total_paise": 90000},
        ]
    }
    r1 = c.post("/api/imports", files={"file": ("file_one.json", json.dumps(rec).encode(), "application/json")}).json()
    assert r1["inserted"] == 1
    assert r1["skipped_duplicates"] == 1

    # Different filename, identical content -> skipped
    r2 = c.post("/api/imports", files={"file": ("file_two_renamed.json", json.dumps(rec).encode(), "application/json")}).json()
    assert r2["inserted"] == 0
    assert r2["skipped_duplicates"] == 2

    # Conflicting record (same invoice_number, different total_paise) -> flagged, never overwritten
    conflict = {
        "records": [
            {"record_type": "invoice", "direction": "RECEIVABLE", "customer_ref": "CUST-A", "invoice_number": "IDEM-100", "issue_date": "2026-05-01", "due_date": "2026-05-15", "currency": "INR", "total_paise": 99999}
        ]
    }
    r3 = c.post("/api/imports", files={"file": ("conflict.json", json.dumps(conflict).encode(), "application/json")}).json()
    assert r3["inserted"] == 0
    assert r3["conflicts"] == 1
    inv = next(x for x in c.get("/api/invoices").json() if x["invoice_number"] == "IDEM-100")
    assert inv["total_paise"] == 90000


def test_partial_import_success(client):
    c, _ = client
    _login(c)

    payload = {
        "records": [
            {"record_type": "customer", "name": "Valid Partial Co", "external_ref": "CUST-PARTIAL"},
            {"record_type": "customer", "name": ""},  # invalid
        ]
    }
    res = c.post("/api/imports", files={"file": ("partial.json", json.dumps(payload).encode(), "application/json")})
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "partial_success"
    assert body["inserted"] == 1
    assert body["rejected"] == 1


def test_unauthorized_and_cross_tenant_import_isolation(client):
    c, SessionMaker = client

    # Unauthorized
    r_unauth = c.post("/api/imports", files={"file": ("a.json", b'{"records":[]}', "application/json")})
    assert r_unauth.status_code == 401

    # Business 1 imports a batch
    _login(c, "owner@northstar.demo", "WasoolDemo@123")
    b1 = c.post(
        "/api/imports",
        files={"file": ("b1.json", json.dumps({"records": [{"record_type": "customer", "name": "B1 Only", "external_ref": "B1-C"}]}).encode(), "application/json")},
    ).json()
    db = SessionMaker()
    try:
        cust_b1 = db.query(Customer).filter_by(business_id=1, external_ref="B1-C").first()
        assert cust_b1 is not None
    finally:
        db.close()

    # Business 2 logs in: cannot see Business 1 batch, cannot reference Business 1 customer_id
    c.post("/api/auth/logout")
    _login(c, "other@demo.test", "OtherDemo@123")
    assert c.get("/api/imports").json() == []
    assert c.get(f"/api/imports/{b1['batch_id']}").status_code == 404

    cross = {
        "records": [
            {
                "record_type": "invoice",
                "direction": "RECEIVABLE",
                "customer_id": cust_b1.id,
                "invoice_number": "CROSS-1",
                "issue_date": "2026-05-01",
                "due_date": "2026-05-10",
                "currency": "INR",
                "total_paise": 5000,
            }
        ]
    }
    res_cross = c.post("/api/imports", files={"file": ("cross.json", json.dumps(cross).encode(), "application/json")}).json()
    assert res_cross["inserted"] == 0
    assert res_cross["rejected"] == 1


def test_memory_retention_after_commit_and_failure_recovery(client, monkeypatch):
    c, SessionMaker = client
    _login(c)

    # 1. Failed DB commit must NOT trigger memory retention
    class SpyMemory:
        configured = True
        calls = 0

        def sync_business(self, db, *, business_id):
            SpyMemory.calls += 1
            return {"retained": 1, "skipped": 0, "failed": 0, "available": True}

    db = SessionMaker()
    try:
        def boom_commit():
            raise OSError("disk full")

        monkeypatch.setattr(db, "commit", boom_commit)
        with pytest.raises(RuntimeError, match="Database transaction failed"):
            execute_import_dataset(
                db,
                business_id=1,
                actor_user_id=1,
                content=json.dumps({"records": [{"record_type": "customer", "name": "Never Committed"}]}).encode(),
                filename="fail.json",
                memory_service=SpyMemory(),
            )
        assert SpyMemory.calls == 0
    finally:
        db.close()

    # 2. Successful commit triggers memory retention
    monkeypatch.setenv("HINDSIGHT_API_KEY", "test-key")
    from hindsight_client import Hindsight

    retained_docs = []
    fail_mode = {"on": False}

    class MockHindsight:
        def __init__(self, *args, **kwargs):
            pass

        def create_bank(self, **kwargs):
            return {"ok": True}

        def get_bank_config(self, bank_id):
            return {"bank_id": bank_id}

        def retain(self, **kwargs):
            if fail_mode["on"]:
                raise RuntimeError("hindsight down")
            retained_docs.append(kwargs["document_id"])
            return {"ok": True}

        def close(self):
            pass

    monkeypatch.setattr("hindsight_client.Hindsight", MockHindsight)
    # Reset cached memory service so it picks up HINDSIGHT_API_KEY
    app.state.memory_service = None

    inv_payload = {
        "records": [
            {
                "record_type": "invoice",
                "direction": "RECEIVABLE",
                "customer_ref": "CUST-A",
                "invoice_number": "MEM-INGEST-1",
                "issue_date": "2026-06-01",
                "due_date": "2026-06-15",
                "currency": "INR",
                "total_paise": 75000,
            }
        ]
    }
    res_ok = c.post("/api/imports", files={"file": ("mem_ok.json", json.dumps(inv_payload).encode(), "application/json")}).json()
    assert res_ok["inserted"] == 1
    assert res_ok["memory_sync"]["status"] == "synced"
    assert any(d.startswith("invoice:") for d in retained_docs)

    # 3. Failed validation / 0 inserts must NOT call retain
    before_count = len(retained_docs)
    bad_payload = {"records": [{"record_type": "invoice", "direction": "RECEIVABLE", "invoice_number": "NO-CUR"}]}
    res_bad = c.post("/api/imports", files={"file": ("mem_bad.json", json.dumps(bad_payload).encode(), "application/json")}).json()
    assert res_bad["inserted"] == 0
    assert len(retained_docs) == before_count

    # 4. Memory retention failure after DB commit keeps DB records & allows recovery sync
    fail_mode["on"] = True
    inv_payload_2 = {
        "records": [
            {
                "record_type": "invoice",
                "direction": "RECEIVABLE",
                "customer_ref": "CUST-A",
                "invoice_number": "MEM-INGEST-2",
                "issue_date": "2026-06-02",
                "due_date": "2026-06-16",
                "currency": "INR",
                "total_paise": 85000,
            }
        ]
    }
    res_mem_fail = c.post("/api/imports", files={"file": ("mem_fail.json", json.dumps(inv_payload_2).encode(), "application/json")}).json()
    assert res_mem_fail["inserted"] == 1
    assert res_mem_fail["memory_sync"]["status"] == "failed"
    assert res_mem_fail["warnings"]
    assert any(x["invoice_number"] == "MEM-INGEST-2" for x in c.get("/api/invoices").json())

    # Recovery via /api/agent/memory/sync
    fail_mode["on"] = False
    rec_res = c.post("/api/agent/memory/sync").json()
    assert rec_res["retained"] >= 1
    assert rec_res["failed"] == 0
