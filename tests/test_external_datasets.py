from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from data.demo_seed import seed_demo_data
from data.external_datasets.transform_leaklens import transform_leaklens_to_wasool_json
from database import Base, SessionLocal, create_db_engine, get_db
from main import app

PROCESSED_PATH = Path(__file__).resolve().parent.parent / "data" / "external_datasets" / "processed" / "leaklens_ripplecash.json"
MANIFEST_PATH = Path(__file__).resolve().parent.parent / "data" / "external_datasets" / "manifests" / "dataset_manifest.json"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'test_ext.db').as_posix()}")
    monkeypatch.setenv("DEMO_MODE", "false")
    monkeypatch.setenv("GROQ_API_KEY", "")
    monkeypatch.setenv("GROQ_MODEL", "")
    monkeypatch.setenv("HINDSIGHT_API_KEY", "")

    engine = create_db_engine(f"sqlite:///{(tmp_path / 'test_ext.db').as_posix()}")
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

    with TestClient(app) as c:
        yield c, TestingSession
    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def _login(c: TestClient, email: str = "owner@northstar.demo", password: str = "WasoolDemo@123"):
    r = c.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200
    return r


def test_external_dataset_manifest_and_deterministic_transform():
    assert MANIFEST_PATH.exists()
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    assert manifest["datasets"][0]["dataset_id"] == "leaklens_ripplecash_v1"
    assert manifest["datasets"][0]["safe_for_repository"] is True

    generated = transform_leaklens_to_wasool_json()
    committed = json.loads(PROCESSED_PATH.read_text(encoding="utf-8"))
    assert generated == committed
    total = sum(len(v) for v in generated.values())
    assert total == 361


def test_external_dataset_validate_import_idempotency_and_isolation(client):
    c, _ = client
    _login(c)

    raw_bytes = PROCESSED_PATH.read_bytes()

    # 1. Dry-run validation
    val_res = c.post("/api/imports/validate", files={"file": ("leaklens_ripplecash.json", raw_bytes, "application/json")})
    assert val_res.status_code == 200
    val_body = val_res.json()
    assert val_body["total_received"] == 361
    assert val_body["inserted"] == 361
    assert val_body["rejected"] == 0
    assert val_body["conflicts"] == 0

    # 2. Execute import
    imp_res = c.post("/api/imports", files={"file": ("leaklens_ripplecash.json", raw_bytes, "application/json")})
    assert imp_res.status_code == 200
    imp_body = imp_res.json()
    assert imp_body["status"] == "completed"
    assert imp_body["inserted"] == 361
    assert imp_body["rejected"] == 0
    assert imp_body["conflicts"] == 0

    # 3. Idempotent re-import (even with different filename)
    imp_again = c.post("/api/imports", files={"file": ("renamed_copy.json", raw_bytes, "application/json")})
    assert imp_again.status_code == 200
    again_body = imp_again.json()
    assert again_body["inserted"] == 0
    assert again_body["skipped_duplicates"] == 361

    # 4. Tenant isolation: Business 2 sees none of Business 1's imported records
    assert c.post("/api/auth/logout").status_code == 200
    _login(c, email="other@demo.test", password="OtherDemo@123")
    assert c.get("/api/customers").json() == []
    assert c.get("/api/suppliers").json() == []
    assert c.get("/api/invoices").json() == []
    assert c.get("/api/events").json() == []


def test_external_dataset_financial_intelligence_scenarios(client, monkeypatch):
    c, _ = client
    _login(c)

    raw_bytes = PROCESSED_PATH.read_bytes()
    assert c.post("/api/imports", files={"file": ("leaklens_ripplecash.json", raw_bytes, "application/json")}).json()["inserted"] == 361

    # Scenario A: Recurring supplier charges & rate-above-contract observations
    suppliers = {s["external_ref"]: s for s in c.get("/api/suppliers").json()}
    godavari = suppliers["LL-SUP-1"]
    vizag = suppliers["LL-SUP-2"]
    charminar = suppliers["LL-SUP-3"]

    god_hist = c.get(f"/api/suppliers/{godavari['id']}/invoice-history").json()
    god_totals: dict[str, int] = {}
    for r in god_hist["repeated_charges"]:
        god_totals[r["description"]] = god_totals.get(r["description"], 0) + r["occurrences"]
    assert god_totals.get("Facility Surcharge") == 5
    assert god_totals.get("Handling & Service Fee") == 2

    char_hist = c.get(f"/api/suppliers/{charminar['id']}/invoice-history").json()
    char_descs = {r["description"]: r["occurrences"] for r in char_hist["repeated_charges"]}
    assert char_descs.get("Fuel Adjustment Surcharge") == 3

    vizag_hist = c.get(f"/api/suppliers/{vizag['id']}/invoice-history").json()
    assert len(vizag_hist["price_observations"]) == 8
    assert all(p["delta_paise"] > 0 for p in vizag_hist["price_observations"])

    # Scenario B: Customer payment delays & overdue invoices
    customers = {cu["external_ref"]: cu for cu in c.get("/api/customers").json()}
    sharma = customers["LL-CUST-1"]
    bright = customers["LL-CUST-4"]

    sharma_hist = c.get(f"/api/customers/{sharma['id']}/payment-history").json()
    assert sharma_hist["summary"]["overdue_invoice_count"] == 1
    assert sharma_hist["summary"]["overdue_amount_paise"] == 36000000

    bright_hist = c.get(f"/api/customers/{bright['id']}/payment-history").json()
    assert bright_hist["summary"]["overdue_invoice_count"] == 1
    assert bright_hist["summary"]["overdue_amount_paise"] == 26500000

    # Scenario C/D: Delivery delays & financial events reflected in dashboard/timeline
    dash = c.get("/api/dashboard/summary").json()
    assert len(dash["delivery_delays"]) >= 3
    events = c.get("/api/events").json()
    assert any("Sharma Traders" in e["title"] for e in events)

    # Mocked Hindsight + Groq agent end-to-end check on imported dataset
    retained_docs = []

    class MockHindsight:
        def __init__(self, *args, **kwargs):
            pass

        def create_bank(self, **kwargs):
            return {"ok": True}

        def get_bank_config(self, bank_id):
            return {"bank_id": bank_id}

        def retain(self, **kwargs):
            retained_docs.append(kwargs["document_id"])
            return {"ok": True}

        def recall(self, **kwargs):
            return SimpleNamespace(results=[
                SimpleNamespace(
                    text="Godavari Packaging Solutions charged Facility Surcharge 5 times and Handling & Service Fee.",
                    document_id="repeated_charge:godavari",
                    type="world",
                    date=None,
                    context="supplier_repeated_charge",
                    metadata={"source_type": "repeated_charge"},
                )
            ])

        def close(self):
            pass

    class FakeCompletions:
        def create(self, **kwargs):
            msgs = kwargs.get("messages", [])
            if any(m.get("role") == "tool" for m in msgs):
                tool_json = next(m["content"] for m in msgs if m.get("role") == "tool")
                assert "Godavari Packaging Solutions" in tool_json
                return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
                    content="**Observed pattern:** Godavari Packaging Solutions has repeated Facility Surcharge (5 times) and Handling & Service Fee (2 times).",
                    tool_calls=None,
                ))])
            tc = SimpleNamespace(id="tc_ext_1", function=SimpleNamespace(name="get_repeated_supplier_charges", arguments="{}"))
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[tc]))])

    class FakeGroq:
        def __init__(self, *args, **kwargs):
            self.chat = SimpleNamespace(completions=FakeCompletions())

    monkeypatch.setenv("HINDSIGHT_API_KEY", "test-hindsight")
    monkeypatch.setenv("GROQ_API_KEY", "test-groq")
    monkeypatch.setenv("GROQ_MODEL", "llama-3.3-70b-versatile")
    monkeypatch.setattr("hindsight_client.Hindsight", MockHindsight)
    monkeypatch.setattr("groq.Groq", FakeGroq)
    app.state.memory_service = None
    app.state.agent_service = None

    sync_res = c.post("/api/agent/memory/sync")
    assert sync_res.status_code == 200
    assert sync_res.json()["retained"] > 100
    assert any(d.startswith("repeated_charge:") for d in retained_docs)

    chat_res = c.post("/api/agent/chat", json={"message": "Check repeated supplier charges for Godavari Packaging"})
    assert chat_res.status_code == 200
    assert "Godavari Packaging Solutions" in chat_res.json()["answer"]
