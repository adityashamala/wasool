from datetime import date

import pytest

from database import Base, SessionLocal, create_db_engine
from models import Business
from repositories import (
    compute_money_totals,
    create_customer,
    create_invoice,
    create_payment,
    create_supplier,
    invoice_outstanding_paise,
)


@pytest.fixture()
def db(tmp_path, monkeypatch):
    # Isolated DB per test; no external APIs.
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_MODEL", raising=False)
    monkeypatch.delenv("HINDSIGHT_API_KEY", raising=False)

    engine = create_db_engine(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    TestingSession = SessionLocal
    TestingSession.configure(bind=engine)
    Base.metadata.create_all(bind=engine)
    session = TestingSession()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def test_partial_payment_and_outstanding_balance(db):
    biz = Business(name="Biz")
    db.add(biz)
    db.flush()
    cust = create_customer(db, business_id=biz.id, name="Customer A")
    inv = create_invoice(
        db,
        business_id=biz.id,
        direction="RECEIVABLE",
        customer_id=cust.id,
        supplier_id=None,
        invoice_number="INV-1",
        issue_date=date(2026, 1, 1),
        due_date=date(2026, 1, 10),
        subtotal_paise=5000000,
        tax_paise=0,
        total_paise=5000000,
        source="test",
        source_ref="t:inv1",
        items=[],
    )
    db.commit()

    assert invoice_outstanding_paise(db, business_id=biz.id, invoice_id=inv.id) == 5000000

    create_payment(
        db,
        business_id=biz.id,
        direction="RECEIVED",
        customer_id=cust.id,
        supplier_id=None,
        amount_paise=2000000,
        payment_date=date(2026, 1, 5),
        source="test",
        source_ref="t:pay1",
        allocations=[{"invoice_id": inv.id, "amount_paise": 2000000}],
    )
    db.commit()

    assert invoice_outstanding_paise(db, business_id=biz.id, invoice_id=inv.id) == 3000000


def test_receivables_payables_separation(db):
    biz = Business(name="Biz")
    db.add(biz)
    db.flush()
    cust = create_customer(db, business_id=biz.id, name="Customer A")
    supp = create_supplier(db, business_id=biz.id, name="Supplier B")

    create_invoice(
        db,
        business_id=biz.id,
        direction="RECEIVABLE",
        customer_id=cust.id,
        supplier_id=None,
        invoice_number="AR-1",
        issue_date=date(2026, 1, 1),
        due_date=date(2026, 1, 10),
        subtotal_paise=10000,
        tax_paise=0,
        total_paise=10000,
        source="test",
        source_ref="t:ar1",
    )
    create_invoice(
        db,
        business_id=biz.id,
        direction="PAYABLE",
        customer_id=None,
        supplier_id=supp.id,
        invoice_number="AP-1",
        issue_date=date(2026, 1, 1),
        due_date=date(2026, 1, 10),
        subtotal_paise=7000,
        tax_paise=0,
        total_paise=7000,
        source="test",
        source_ref="t:ap1",
    )
    db.commit()

    totals = compute_money_totals(db, business_id=biz.id, today=date(2026, 1, 15))
    assert totals.receivables_paise == 10000
    assert totals.payables_paise == 7000
    assert totals.overdue_receivables_paise == 10000
    assert totals.overdue_payables_paise == 7000


def test_overdue_status_is_deterministic_for_outstanding_past_due_invoice(db):
    """Past-due outstanding invoice must be overdue, never open; paid is never overdue."""
    from repositories import compute_invoice_status, effective_invoice_status
    biz = Business(name="Biz")
    db.add(biz)
    db.flush()
    cust = create_customer(db, business_id=biz.id, name="Customer A")
    inv = create_invoice(
        db,
        business_id=biz.id,
        direction="RECEIVABLE",
        customer_id=cust.id,
        supplier_id=None,
        invoice_number="INV-OD-1",
        issue_date=date(2026, 12, 1),
        due_date=date(2026, 12, 12),
        subtotal_paise=3000000,
        tax_paise=0,
        total_paise=3000000,
        source="test",
        source_ref="t:od1",
    )
    # simulate stale stored status
    inv.status = "open"
    db.commit()

    assert compute_invoice_status(total_paise=3000000, allocated_paise=0, due_date=date(2026, 12, 12), today=date(2026, 12, 17)) == "overdue"
    assert effective_invoice_status(inv, allocated_paise=0, today=date(2026, 12, 17)) == "overdue"

    totals = compute_money_totals(db, business_id=biz.id, today=date(2026, 12, 17))
    assert totals.overdue_receivables_paise == 3000000
    assert totals.receivables_paise == 3000000

    # Paid invoice is never overdue (even if stale status says open)
    paid_inv = create_invoice(
        db,
        business_id=biz.id,
        direction="RECEIVABLE",
        customer_id=cust.id,
        supplier_id=None,
        invoice_number="INV-OD-2",
        issue_date=date(2026, 11, 1),
        due_date=date(2026, 12, 1),
        subtotal_paise=10000,
        tax_paise=0,
        total_paise=10000,
        source="test",
        source_ref="t:od2",
    )
    paid_inv.status = "open"  # stale
    db.commit()
    assert effective_invoice_status(paid_inv, allocated_paise=10000, today=date(2026, 12, 17)) == "paid"
