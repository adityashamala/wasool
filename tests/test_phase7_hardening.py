from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from config import Settings
from data.demo_seed import seed_demo_data
from database import Base, SessionLocal, create_db_engine, get_db
from main import app
from memory_service import HindsightMemoryService
from models import AuditEvent


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'test_p7.db').as_posix()}")
    monkeypatch.setenv("DEMO_MODE", "false")
    monkeypatch.setenv("GROQ_API_KEY", "")
    monkeypatch.setenv("GROQ_MODEL", "")
    monkeypatch.setenv("HINDSIGHT_API_KEY", "")

    engine = create_db_engine(f"sqlite:///{(tmp_path / 'test_p7.db').as_posix()}")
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
    app.state.memory_service = None
    app.state.agent_service = None
    if getattr(app.state, "rate_limiter", None) is not None:
        app.state.rate_limiter.reset()

    with TestClient(app, raise_server_exceptions=False) as c:
        yield c, TestingSession
    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def _login(c: TestClient, email: str = "owner@northstar.demo", password: str = "WasoolDemo@123"):
    return c.post("/api/auth/login", json={"email": email, "password": password})


def test_security_headers_and_frontend_pages(client):
    c, _ = client
    for path in ["/login", "/dashboard", "/customers", "/suppliers", "/timeline", "/intelligence", "/imports", "/reports"]:
        r = c.get(path)
        assert r.status_code == 200
        assert r.headers.get("X-Content-Type-Options") == "nosniff"
        assert r.headers.get("X-Frame-Options") == "DENY"
        assert r.headers.get("Referrer-Policy") == "same-origin"

    # Verify frontend JS fixes for case-insensitive direction matching
    dash_js = c.get("/static/js/dashboard.js").text
    rep_js = c.get("/static/js/reports.js").text
    assert "toLowerCase() === 'receivable'" in dash_js
    assert "toLowerCase() === 'receivable'" in rep_js
    assert "toLowerCase() === 'payable'" in rep_js


def test_rate_limiting_login_and_imports(client):
    c, _ = client
    # 20 allowed login attempts per 60s; 21st should return 429
    for _ in range(20):
        r = _login(c, password="wrong-password")
        assert r.status_code == 401
    r_limited = _login(c, password="wrong-password")
    assert r_limited.status_code == 429
    assert "Retry-After" in r_limited.headers

    # Reset limiter and test import rate limit
    app.state.rate_limiter.reset()
    assert _login(c).status_code == 200
    payload = json.dumps({"records": [{"record_type": "customer", "name": "RL Co"}]}).encode()
    for _ in range(15):
        r = c.post("/api/imports", files={"file": ("rl.json", payload, "application/json")})
        assert r.status_code == 200
    r_imp_limited = c.post("/api/imports", files={"file": ("rl.json", payload, "application/json")})
    assert r_imp_limited.status_code == 429


def test_audit_logging_and_tenant_isolation(client):
    c, SessionMaker = client

    # Failed login recorded without password
    assert _login(c, password="WrongPassword!").status_code == 401
    # Successful login
    assert _login(c).status_code == 200

    # Import dataset
    payload = json.dumps({"records": [{"record_type": "customer", "name": "Audit Customer", "external_ref": "AUD-1"}]}).encode()
    assert c.post("/api/imports", files={"file": ("aud.json", payload, "application/json")}).status_code == 200

    # Logout
    assert c.post("/api/auth/logout").status_code == 200
    assert c.get("/api/audit").status_code == 401

    # Re-login as Business 1 and check audit events
    assert _login(c).status_code == 200
    audits = c.get("/api/audit").json()
    actions = [a["action"] for a in audits]
    assert "AUTH_LOGIN_FAILED" in actions
    assert "AUTH_LOGIN_SUCCESS" in actions
    assert "DATASET_IMPORT" in actions
    assert "AUTH_LOGOUT" in actions
    assert "WrongPassword!" not in json.dumps(audits)

    # Business 2 cannot see Business 1 audit events
    assert c.post("/api/auth/logout").status_code == 200
    assert _login(c, email="other@demo.test", password="OtherDemo@123").status_code == 200
    b2_audits = c.get("/api/audit").json()
    assert all(a["business_id"] == 2 for a in b2_audits)
    assert not any(a["action"] == "DATASET_IMPORT" for a in b2_audits)


def test_cross_session_hindsight_memory_persistence_and_isolation(client, monkeypatch):
    _, SessionMaker = client

    # Stateful bank store simulating persistent Hindsight service across separate sessions
    store: dict[str, list[dict]] = {}

    class StatefulHindsight:
        def __init__(self, *args, **kwargs):
            pass

        def create_bank(self, **kwargs):
            store.setdefault(kwargs["bank_id"], [])
            return {"ok": True}

        def get_bank_config(self, bank_id):
            if bank_id not in store:
                raise RuntimeError("not found")
            return {"bank_id": bank_id}

        def retain(self, **kwargs):
            bank = store.setdefault(kwargs["bank_id"], [])
            bank.append({
                "document_id": kwargs["document_id"],
                "text": kwargs["content"],
                "context": kwargs.get("context"),
                "metadata": kwargs.get("metadata"),
            })
            return {"ok": True}

        def recall(self, **kwargs):
            bank = store.get(kwargs["bank_id"], [])
            q = kwargs["query"].lower()
            matches = [
                SimpleNamespace(**doc, type="world", date=None)
                for doc in bank
                if any(tok in doc["text"].lower() for tok in q.split() if len(tok) > 3)
            ]
            return SimpleNamespace(results=matches)

        def close(self):
            pass

    monkeypatch.setattr("hindsight_client.Hindsight", StatefulHindsight)
    settings = Settings(
        groq_api_key="",
        groq_model="",
        hindsight_api_key="test-key",
        hindsight_base_url="https://hindsight.example.test",
        secret_key="test-secret",
        database_url="sqlite:///:memory:",
        demo_mode=False,
    )

    # Session 1: retain business 1 memories
    svc1 = HindsightMemoryService(settings)
    db = SessionMaker()
    try:
        res = svc1.sync_business(db, business_id=1)
        db.commit()
        assert res["retained"] > 0
    finally:
        db.close()
        svc1.close()

    # Session 2 (brand-new service instance): recall for business 1 succeeds, business 2 is isolated
    svc2 = HindsightMemoryService(settings)
    try:
        rec1 = svc2.recall(business_id=1, query="Supplier B Additional service fee")
        assert len(rec1["results"]) > 0
        assert any("Additional service fee" in r["text"] for r in rec1["results"])

        rec2 = svc2.recall(business_id=2, query="Supplier B Additional service fee")
        assert rec2["results"] == []
    finally:
        svc2.close()


def test_end_to_end_import_to_agent_factuality(client, monkeypatch):
    c, _ = client
    assert _login(c).status_code == 200

    # Import a new supplier with a repeated unexplained fee
    dataset = {
        "suppliers": [{"name": "Apex Freight", "external_ref": "SUP-APEX"}],
        "invoices": [
            {
                "direction": "PAYABLE",
                "supplier_ref": "SUP-APEX",
                "invoice_number": "APX-001",
                "issue_date": "2026-07-01",
                "due_date": "2026-07-15",
                "currency": "INR",
                "total_paise": 150000,
                "items": [{"description": "Fuel surcharge fee", "quantity": 1, "actual_unit_price_paise": 150000, "line_total_paise": 150000, "charge_type": "SERVICE_FEE", "is_discrepancy_flag": True}],
            },
            {
                "direction": "PAYABLE",
                "supplier_ref": "SUP-APEX",
                "invoice_number": "APX-002",
                "issue_date": "2026-08-01",
                "due_date": "2026-08-15",
                "currency": "INR",
                "total_paise": 150000,
                "items": [{"description": "Fuel surcharge fee", "quantity": 1, "actual_unit_price_paise": 150000, "line_total_paise": 150000, "charge_type": "SERVICE_FEE", "is_discrepancy_flag": True}],
            },
        ],
    }
    imp = c.post("/api/imports", files={"file": ("apex.json", json.dumps(dataset).encode(), "application/json")})
    assert imp.status_code == 200
    assert imp.json()["inserted"] == 3

    # Verify dashboard reflects repeated charge alert for Apex Freight
    dash = c.get("/api/dashboard/summary").json()
    assert any(a["supplier_name"] == "Apex Freight" and a["description"] == "Fuel surcharge fee" for a in dash["repeated_charge_alerts"])

    # Mock Groq to verify agent tool-calling retrieves Apex Freight evidence
    class FakeCompletions:
        def create(self, **kwargs):
            msgs = kwargs.get("messages", [])
            if any(m.get("role") == "tool" for m in msgs):
                tool_json = next(m["content"] for m in msgs if m.get("role") == "tool")
                assert "Fuel surcharge fee" in tool_json
                return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
                    content="**Observed pattern:** Apex Freight charged Fuel surcharge fee (₹1,500.00) 2 times between 2026-07-01 and 2026-08-01.",
                    tool_calls=None,
                ))])
            tc = SimpleNamespace(id="tc_1", function=SimpleNamespace(name="get_repeated_supplier_charges", arguments="{}"))
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[tc]))])

    class FakeGroq:
        def __init__(self, *args, **kwargs):
            self.chat = SimpleNamespace(completions=FakeCompletions())

    monkeypatch.setenv("GROQ_API_KEY", "test-groq")
    monkeypatch.setenv("GROQ_MODEL", "llama-3.3-70b-versatile")
    monkeypatch.setattr("groq.Groq", FakeGroq)
    app.state.agent_service = None

    chat_res = c.post("/api/agent/chat", json={"message": "Are there repeated supplier charges?"})
    assert chat_res.status_code == 200
    body = chat_res.json()
    assert "Apex Freight" in body["answer"]
    assert "Fuel surcharge fee" in body["answer"]
    assert any("Apex Freight" in e["label"] for e in body["evidence"])
