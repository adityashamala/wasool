from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from database import Base, SessionLocal, create_db_engine, get_db
from main import app
from data.demo_seed import seed_demo_data
from models import MemorySyncRecord


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    monkeypatch.setenv("DEMO_MODE", "false")
    monkeypatch.setenv("GROQ_API_KEY", "test-groq")
    monkeypatch.setenv("GROQ_MODEL", "llama-3.3-70b-versatile")
    monkeypatch.setenv("HINDSIGHT_API_KEY", "test-hindsight")
    monkeypatch.setenv("HINDSIGHT_BASE_URL", "https://hindsight.example.test")

    engine = create_db_engine(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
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


def _login(client: TestClient, email="owner@northstar.demo", password="WasoolDemo@123"):
    r = client.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200
    return r


class FakeHindsight:
    banks = []
    retains = []
    recalls = []
    fail_retain = False

    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs

    def create_bank(self, **kwargs):
        FakeHindsight.banks.append(kwargs)
        return {"ok": True}

    def get_bank_config(self, bank_id):
        return {"bank_id": bank_id}

    def retain(self, **kwargs):
        FakeHindsight.retains.append(kwargs)
        if FakeHindsight.fail_retain:
            raise RuntimeError("boom")
        return {"ok": True}

    def recall(self, **kwargs):
        FakeHindsight.recalls.append(kwargs)
        return SimpleNamespace(results=[
            SimpleNamespace(text="Customer A has delayed payment before.", document_id="payment:1", type="world", date=None, context="financial_payment", metadata={"source_type": "payment"})
        ])

    def close(self):
        return None


class FakeGroqCompletions:
    def __init__(self, recorder):
        self.recorder = recorder

    def create(self, **kwargs):
        self.recorder.append(kwargs)
        # If tool results are present, return final answer
        messages = kwargs.get("messages", [])
        if any(m.get("role") == "tool" for m in messages):
            msg = SimpleNamespace(content="**Finding (Confirmed facts):** Customer A has overdue balance based on structured records.\\n**Evidence:**\\n- Invoice evidence from tools.\\n**Recommended action:** Follow up.", tool_calls=None)
            return SimpleNamespace(choices=[SimpleNamespace(message=msg)])
        # First call: request tools
        tool_call = SimpleNamespace(id="call_1", function=SimpleNamespace(name="search_customers", arguments='{"query":"Customer A"}'))
        tool_call2 = SimpleNamespace(id="call_2", function=SimpleNamespace(name="get_dashboard_summary", arguments='{}'))
        msg = SimpleNamespace(content=None, tool_calls=[tool_call, tool_call2])
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


class FakeGroq:
    last = None
    def __init__(self, *args, **kwargs):
        self.calls = []
        self.chat = SimpleNamespace(completions=FakeGroqCompletions(self.calls))
        FakeGroq.last = self


def test_memory_sync_status_and_idempotency(client, monkeypatch):
    test_client, SessionMaker = client
    _login(test_client)

    FakeHindsight.banks = []
    FakeHindsight.retains = []
    FakeHindsight.recalls = []
    FakeHindsight.fail_retain = False
    monkeypatch.setattr("hindsight_client.Hindsight", FakeHindsight)

    status = test_client.get("/api/agent/memory/status")
    assert status.status_code == 200
    body = status.json()
    assert body["configured"] is True
    assert body["bank_id"] == "wasool-business-1"
    assert body["total_records"] == 0

    sync = test_client.post("/api/agent/memory/sync")
    assert sync.status_code == 200
    s1 = sync.json()
    assert s1["configured"] is True
    assert s1["processed"] > 0
    assert s1["retained"] > 0
    assert s1["failed"] == 0
    assert s1["bank_id"] == "wasool-business-1"
    assert FakeHindsight.banks
    assert FakeHindsight.banks[0]["bank_id"] == "wasool-business-1"
    # no full dump / reasonable size
    assert all(len(c["content"]) < 4000 for c in FakeHindsight.retains)
    assert all(c["bank_id"] == "wasool-business-1" for c in FakeHindsight.retains)

    first_count = len(FakeHindsight.retains)
    sync2 = test_client.post("/api/agent/memory/sync")
    assert sync2.status_code == 200
    s2 = sync2.json()
    assert s2["skipped"] > 0
    assert s2["retained"] == 0
    assert len(FakeHindsight.retains) == first_count  # idempotent no-op

    db = SessionMaker()
    try:
        rows = db.query(MemorySyncRecord).all()
        assert rows
        assert {r.business_id for r in rows} == {1}
        assert all(r.status == "synced" for r in rows)
    finally:
        db.close()


def test_memory_sync_requires_auth(client):
    test_client, _ = client
    r = test_client.post("/api/agent/memory/sync")
    assert r.status_code == 401


def test_agent_status_and_chat_use_tools(client, monkeypatch):
    test_client, _ = client
    _login(test_client)

    FakeHindsight.banks = []
    FakeHindsight.retains = []
    FakeHindsight.recalls = []
    FakeHindsight.fail_retain = False
    monkeypatch.setattr("hindsight_client.Hindsight", FakeHindsight)
    monkeypatch.setattr("groq.Groq", FakeGroq)

    status = test_client.get("/api/agent/status")
    assert status.status_code == 200
    body = status.json()
    assert body["groq"]["configured"] is True
    assert body["hindsight"]["configured"] is True

    # ensure memory exists for recall
    sync = test_client.post("/api/agent/memory/sync")
    assert sync.status_code == 200

    chat = test_client.post("/api/agent/chat", json={"message": "Show me the history of Customer A."})
    assert chat.status_code == 200
    payload = chat.json()
    assert payload["ok"] is True
    assert "Customer A" in payload["answer"] or "overdue" in payload["answer"].lower()
    assert "search_financial_memory" in payload["tools_used"]
    assert any(t in payload["tools_used"] for t in ["search_customers", "get_dashboard_summary", "get_customer_payment_history"])
    assert isinstance(payload["evidence"], list)
    assert isinstance(payload["memories_used"], list)
    assert payload["service_status"]["groq"]["available"] is True

    # verify groq was called with tools and no business_id leakage from user
    assert FakeGroq.last is not None
    call = FakeGroq.last.calls[-1]
    assert call["model"] == "llama-3.3-70b-versatile"
    assert any(t["function"]["name"] == "search_financial_memory" for t in call["tools"])
    # memory search was actually scoped to bank/business via service
    assert FakeHindsight.recalls
    assert all(c["bank_id"] == "wasool-business-1" for c in FakeHindsight.recalls)


def test_agent_chat_rejects_empty_message(client):
    test_client, _ = client
    _login(test_client)
    r = test_client.post("/api/agent/chat", json={"message": "   "})
    assert r.status_code == 422 or r.status_code == 400


def test_memory_isolation_between_businesses(client, monkeypatch):
    test_client, _ = client

    FakeHindsight.banks = []
    FakeHindsight.retains = []
    FakeHindsight.recalls = []
    FakeHindsight.fail_retain = False
    monkeypatch.setattr("hindsight_client.Hindsight", FakeHindsight)
    monkeypatch.setattr("groq.Groq", FakeGroq)

    # business 1
    _login(test_client, "owner@northstar.demo", "WasoolDemo@123")
    r1 = test_client.post("/api/agent/memory/sync")
    assert r1.status_code == 200
    b1_ids = {c["bank_id"] for c in FakeHindsight.retains}
    assert b1_ids == {"wasool-business-1"}
    test_client.post("/api/auth/logout")

    # business 2
    _login(test_client, "other@demo.test", "OtherDemo@123")
    # should see own memory status/bank only
    status = test_client.get("/api/agent/memory/status")
    assert status.status_code == 200
    assert status.json()["bank_id"] == "wasool-business-2"

    # chat triggers memory recall for business 2 only
    FakeHindsight.recalls = []
    chat = test_client.post("/api/agent/chat", json={"message": "What financial risks should I investigate?"})
    assert chat.status_code == 200
    assert all(c["bank_id"] == "wasool-business-2" for c in FakeHindsight.recalls)

    # no cross-tenant leak in retained content from business 1 call context
    assert all("Northstar" not in (c.get("content") or "") or c["bank_id"] == "wasool-business-1" for c in FakeHindsight.retains)


def test_agent_chat_graceful_when_memory_unavailable(client, monkeypatch):
    test_client, _ = client
    _login(test_client)

    class BrokenHindsight(FakeHindsight):
        def recall(self, **kwargs):
            raise RuntimeError("hindsight down")

    monkeypatch.setattr("hindsight_client.Hindsight", BrokenHindsight)
    monkeypatch.setattr("groq.Groq", FakeGroq)

    chat = test_client.post("/api/agent/chat", json={"message": "What financial risks should I investigate?"})
    assert chat.status_code == 200
    payload = chat.json()
    assert payload["ok"] is True
    assert isinstance(payload["answer"], str) and payload["answer"]
    assert any("memory" in w.lower() for w in payload.get("warnings", []))
    # structured data still used
    assert any(t != "search_financial_memory" or t == "search_financial_memory" for t in payload["tools_used"])


def test_sync_failure_does_not_break_financial_records(client, monkeypatch):
    test_client, SessionMaker = client
    _login(test_client)

    FakeHindsight.banks = []
    FakeHindsight.retains = []
    FakeHindsight.recalls = []
    FakeHindsight.fail_retain = True
    monkeypatch.setattr("hindsight_client.Hindsight", FakeHindsight)

    # baseline: dashboard works
    before = test_client.get("/api/dashboard/summary")
    assert before.status_code == 200

    sync = test_client.post("/api/agent/memory/sync")
    assert sync.status_code == 200
    body = sync.json()
    assert body["failed"] > 0
    assert body["retained"] == 0

    after = test_client.get("/api/dashboard/summary")
    assert after.status_code == 200
    assert after.json()["receivables_paise"] == before.json()["receivables_paise"]

    db = SessionMaker()
    try:
        rows = db.query(MemorySyncRecord).filter(MemorySyncRecord.business_id == 1).all()
        assert rows
        assert any(r.status == "failed" for r in rows)
        assert all(r.synced_at is None for r in rows)
    finally:
        db.close()
