from datetime import date

import pytest

from database import Base, SessionLocal, create_db_engine
from models import Business
from repositories import (
    TenantAccessError,
    create_customer,
    create_invoice,
    get_customer_payment_history,
)


@pytest.fixture()
def db(tmp_path):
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


def test_customer_history_is_tenant_scoped(db):
    biz1 = Business(name="Biz 1")
    biz2 = Business(name="Biz 2")
    db.add_all([biz1, biz2])
    db.flush()

    cust1 = create_customer(db, business_id=biz1.id, name="Customer A")
    create_invoice(
        db,
        business_id=biz1.id,
        direction="RECEIVABLE",
        customer_id=cust1.id,
        supplier_id=None,
        invoice_number="INV-1",
        issue_date=date(2026, 1, 1),
        due_date=date(2026, 1, 10),
        subtotal_paise=1000,
        tax_paise=0,
        total_paise=1000,
        source="test",
        source_ref="t:inv1",
    )
    db.commit()

    history = get_customer_payment_history(db, business_id=biz1.id, customer_id=cust1.id)
    assert history["customer_id"] == cust1.id
    assert len(history["invoices"]) == 1

    with pytest.raises(TenantAccessError):
        get_customer_payment_history(db, business_id=biz2.id, customer_id=cust1.id)
