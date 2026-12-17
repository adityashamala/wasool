from datetime import date

import pytest
from fastapi.testclient import TestClient

from database import Base, SessionLocal, create_db_engine, get_db
from main import app
from data.demo_seed import seed_demo_data


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    monkeypatch.setenv("DEMO_MODE", "false")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_MODEL", raising=False)
    monkeypatch.delenv("HINDSIGHT_API_KEY", raising=False)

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
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def login(client, email="owner@northstar.demo", password="WasoolDemo@123"):
    return client.post("/api/auth/login", json={"email": email, "password": password})


def test_login_success_and_me(client):
    c, _ = client
    res = login(c)
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    assert body["user"]["email"] == "owner@northstar.demo"
    me = c.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["business_id"] == body["user"]["business_id"]


def test_login_invalid_password(client):
    c, _ = client
    res = login(c, password="wrong")
    assert res.status_code == 401


def test_logout_and_unauthenticated_access(client):
    c, _ = client
    assert login(c).status_code == 200
    assert c.post("/api/auth/logout").status_code == 200
    assert c.get("/api/auth/me").status_code == 401
    assert c.get("/api/customers").status_code == 401


def test_tenant_isolation_cannot_access_other_business_records(client):
    c, Session = client
    import models as m
    db = Session()
    try:
        cust = db.query(m.Customer).filter_by(business_id=1).first()
        supp = db.query(m.Supplier).filter_by(business_id=1).first()
        pay = db.query(m.Payment).filter_by(business_id=1).first()
        dispute = db.query(m.Dispute).filter_by(business_id=1).first()
    finally:
        db.close()

    assert login(c, email="other@demo.test", password="OtherDemo@123").status_code == 200
    assert c.get("/api/customers").json() == []
    assert c.get("/api/suppliers").json() == []
    assert c.get(f"/api/customers/{cust.id}/payment-history").status_code == 404
    assert c.get(f"/api/suppliers/{supp.id}/invoice-history").status_code == 404
    assert c.get(f"/api/suppliers/{supp.id}/repeated-charges").status_code == 404
    assert c.get("/api/events").json() == []
    assert c.get("/api/events/relationships").json() == []
    summary = c.get("/api/dashboard/summary").json()
    assert summary["business_id"] == 2
    assert summary["receivables_paise"] == 0
    assert c.post("/api/payments/outcomes", json={"payment_id": pay.id, "outcome": "confirmed"}).status_code == 404
    assert c.post("/api/disputes/outcomes", json={"dispute_id": dispute.id, "outcome": "RESOLVED_CORRECTED"}).status_code == 404


def test_customer_payment_intelligence_has_required_fields(client):
    c, Session = client
    assert login(c).status_code == 200
    import models as m
    db = Session()
    try:
        cust = db.query(m.Customer).filter_by(business_id=1, external_ref="CUST-A").first()
    finally:
        db.close()
    res = c.get(f"/api/customers/{cust.id}/payment-history")
    assert res.status_code == 200
    body = res.json()
    s = body["summary"]
    for key in ["total_invoiced_paise","total_paid_paise","outstanding_paise","overdue_invoice_count","overdue_amount_paise","partial_payment_count","promise_count","missed_promise_count"]:
        assert key in s
    assert s["total_invoiced_paise"] == 8000000
    assert s["total_paid_paise"] == 2000000
    assert s["outstanding_paise"] == 6000000
    assert len(body["overdue_invoices"]) >= 1
    assert len(body["partial_payments"]) >= 1
    assert isinstance(body["promises"], list)
    assert isinstance(body["missed_promises"], list)
    assert isinstance(body["followups"], list)
    assert isinstance(body["disputes"], list)


def test_supplier_repeated_charge_detection(client):
    c, Session = client
    assert login(c).status_code == 200
    import models as m
    db = Session()
    try:
        supp = db.query(m.Supplier).filter_by(business_id=1, external_ref="SUP-B").first()
    finally:
        db.close()
    res = c.get(f"/api/suppliers/{supp.id}/repeated-charges")
    assert res.status_code == 200
    findings = res.json()["findings"]
    assert len(findings) == 1
    f = findings[0]
    assert f["description"] == "Additional service fee"
    assert f["occurrences"] == 3
    assert f["amount_paise"] == 200000
    assert f["classification"] == "POTENTIAL_DISCREPANCY"
    assert "evidence" in f


def test_payment_and_dispute_outcome_recording(client):
    c, Session = client
    assert login(c).status_code == 200
    import models as m
    db = Session()
    try:
        pay = db.query(m.Payment).filter_by(business_id=1).first()
        dispute = db.query(m.Dispute).filter_by(business_id=1).first()
        pay_id, dispute_id = pay.id, dispute.id
    finally:
        db.close()
    p = c.post("/api/payments/outcomes", json={"payment_id": pay_id, "outcome": "confirmed", "notes": "Owner confirmed receipt"})
    assert p.status_code == 200
    assert p.json()["event_type"] == "PAYMENT_OUTCOME_RECORDED"
    d = c.post("/api/disputes/outcomes", json={"dispute_id": dispute_id, "outcome": "RESOLVED_CORRECTED", "notes": "Credit note received", "resolved_amount_paise": 200000})
    assert d.status_code == 200
    assert d.json()["event_type"] == "DISPUTE_OUTCOME_RECORDED"
    types = [e["event_type"] for e in c.get("/api/events").json()]
    assert "PAYMENT_OUTCOME_RECORDED" in types
    assert "DISPUTE_OUTCOME_RECORDED" in types


def test_overdue_invoice_status_is_deterministic(client):
    """Regression: past-due invoice with outstanding balance must show overdue (not open). Paid never overdue."""
    c, Session = client
    assert login(c).status_code == 200

    inv = c.get("/api/invoices")
    assert inv.status_code == 200
    rows = inv.json()
    assert rows

    from datetime import date
    today = date.today()

    # Invariant across all returned invoices (this is the reported bug class).
    for r in rows:
        if r["outstanding_paise"] <= 0:
            assert r["status"] == "paid", f"Fully settled invoice {r.get('invoice_number')} must be paid"
        elif r["due_date"] < today.isoformat():
            assert r["status"] == "overdue", f"Past-due outstanding invoice {r.get('invoice_number')} must be overdue, got {r.get('status')}"
        # not overdue / not paid -> open or partially_paid; we don't over-assert here

    # Ensure at least one real overdue case exists (from seed) so the regression is meaningful.
    overdue_candidates = [r for r in rows if r["direction"] == "receivable" and r["outstanding_paise"] > 0 and r["due_date"] < today.isoformat()]
    # Seed dates are relative to date.today(); this should normally be non-empty, but don't make the whole
    # regression depend on clock/date-of-run quirks.
    if not overdue_candidates:
        # fall back: verify via the deterministic case inserted below
        pass

    # Reproduce the exact reported scenario deterministically: due 2026-12-12, outstanding 3000000, today is 2026-12-17.
    # Use the DB session to create an invoice and confirm API returns overdue.
    db = Session()
    try:
        import models as m
        from repositories import create_customer, create_invoice
        biz = db.query(m.Business).filter(m.Business.name == "Northstar Distributors").first()
        cust = db.query(m.Customer).filter(m.Customer.business_id == biz.id).first()
        inv = create_invoice(
            db,
            business_id=biz.id,
            direction="RECEIVABLE",
            customer_id=cust.id,
            supplier_id=None,
            invoice_number="INV-REG-OD-1",
            issue_date=date(2026, 11, 27),
            due_date=date(2026, 12, 12),
            subtotal_paise=3000000,
            tax_paise=0,
            total_paise=3000000,
            status="open",  # stale/wrong stored status on purpose
            source="test",
            source_ref="test:reg-overdue-1",
        )
        db.commit()
        inv_id = inv.id
        cust_id = cust.id
    finally:
        db.close()

    rows2 = c.get("/api/invoices").json()
    reg = next(r for r in rows2 if r["invoice_number"] == "INV-REG-OD-1")
    assert reg["due_date"] == "2026-12-12"
    assert reg["total_paise"] == 3000000
    assert reg["paid_paise"] == 0
    assert reg["outstanding_paise"] == 3000000
    assert reg["status"] == "overdue"  # must not be "open"

    # Dashboard must count it as overdue
    dash = c.get("/api/dashboard/summary").json()
    assert dash["overdue_receivables_paise"] >= 3000000

    # Customer history must also report it as overdue
    hist = c.get(f"/api/customers/{cust_id}/payment-history").json()
    inv_row = next(x for x in hist["invoices"] if x["invoice_number"] == "INV-REG-OD-1")
    assert inv_row["status"] == "overdue"
    assert inv_row["outstanding_paise"] == 3000000
