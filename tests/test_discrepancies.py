from datetime import date

import pytest

from database import Base, SessionLocal, create_db_engine
from models import Business
from repositories import create_invoice, create_supplier, detect_repeated_supplier_charges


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


def test_detects_repeated_supplier_service_fee(db):
    biz = Business(name="Biz")
    db.add(biz)
    db.flush()
    supplier = create_supplier(db, business_id=biz.id, name="Supplier B")

    for i, day in enumerate([1, 10, 20], start=1):
        create_invoice(
            db,
            business_id=biz.id,
            direction="PAYABLE",
            customer_id=None,
            supplier_id=supplier.id,
            invoice_number=f"SUP-{i}",
            issue_date=date(2026, 1, day),
            due_date=date(2026, 2, day),
            subtotal_paise=100000,
            tax_paise=0,
            total_paise=120000,
            source="test",
            source_ref=f"t:sup{i}",
            items=[
                {
                    "description": "Materials",
                    "quantity": 1,
                    "expected_unit_price_paise": 100000,
                    "actual_unit_price_paise": 100000,
                    "line_total_paise": 100000,
                    "charge_type": "NORMAL",
                },
                {
                    "description": "Additional service fee",
                    "quantity": 1,
                    "expected_unit_price_paise": 0,
                    "actual_unit_price_paise": 20000,
                    "line_total_paise": 20000,
                    "charge_type": "SERVICE_FEE",
                    "is_discrepancy_flag": True,
                },
            ],
        )
    db.commit()

    findings = detect_repeated_supplier_charges(db, business_id=biz.id, supplier_id=supplier.id)
    assert len(findings) == 1
    finding = findings[0]
    assert finding["description"] == "Additional service fee"
    assert finding["charge_type"] == "SERVICE_FEE"
    assert finding["amount_paise"] == 20000
    assert finding["occurrences"] == 3
    assert finding["classification"] == "POTENTIAL_DISCREPANCY"
