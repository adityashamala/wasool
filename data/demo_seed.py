from __future__ import annotations

from datetime import date, datetime, timedelta

import bcrypt
from sqlalchemy import select
from sqlalchemy.orm import Session

from models import Business, Customer, Dispute, FinancialEvent, InvoiceItem, Supplier, User
from repositories import (
    create_customer,
    create_event_relationship,
    create_financial_event,
    create_invoice,
    create_payment,
    create_supplier,
    get_business,
)

DEMO_BUSINESS_NAME = "Northstar Distributors"
DEMO_USER_EMAIL = "owner@northstar.demo"
DEMO_USER_PASSWORD = "WasoolDemo@123"


def _hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def seed_demo_data(db: Session) -> dict:
    """Idempotent seed for the Phase 1 signature workflow foundation."""
    existing = db.scalar(select(Business).where(Business.name == DEMO_BUSINESS_NAME))
    if existing:
        return {"seeded": False, "business_id": existing.id, "message": "Demo data already present"}

    business = Business(name=DEMO_BUSINESS_NAME)
    db.add(business)
    db.flush()

    user = User(
        business_id=business.id,
        email=DEMO_USER_EMAIL,
        password_hash=_hash_password(DEMO_USER_PASSWORD),
        role="owner",
        is_active=True,
    )
    db.add(user)

    # Second business for isolation tests (no seeded data besides existence).
    other_business = Business(name="Other Business")
    db.add(other_business)
    db.flush()
    db.add(
        User(
            business_id=other_business.id,
            email="other@demo.test",
            password_hash=_hash_password("OtherDemo@123"),
            role="owner",
            is_active=True,
        )
    )

    # Customers
    cust_a = create_customer(
        db,
        business_id=business.id,
        external_ref="CUST-A",
        name="Customer A",
        email="accounts@customera.example",
        phone="9000000001",
    )
    cust_b = create_customer(
        db,
        business_id=business.id,
        external_ref="CUST-B",
        name="Customer B",
        email="buyer@customerb.example",
        phone="9000000002",
    )

    # Suppliers
    supp_b = create_supplier(
        db,
        business_id=business.id,
        external_ref="SUP-B",
        name="Supplier B",
        email="billing@supplierb.example",
        phone="8000000001",
    )
    supp_c = create_supplier(
        db,
        business_id=business.id,
        external_ref="SUP-C",
        name="Supplier C",
        email="sales@supplierc.example",
        phone="8000000002",
    )

    today = date.today()

    # Customer A receivable history (repeated delays / partials) - amounts in paise.
    inv_a1 = create_invoice(
        db,
        business_id=business.id,
        direction="RECEIVABLE",
        customer_id=cust_a.id,
        supplier_id=None,
        invoice_number="INV-A-001",
        issue_date=today - timedelta(days=45),
        due_date=today - timedelta(days=30),
        subtotal_paise=5000000,
        tax_paise=0,
        total_paise=5000000,
        status="open",
        source="seed",
        source_ref="seed:inv-a-001",
        notes="December supplies",
        items=[
            {
                "description": "Goods supplied",
                "quantity": 1,
                "expected_unit_price_paise": 5000000,
                "actual_unit_price_paise": 5000000,
                "line_total_paise": 5000000,
                "charge_type": "NORMAL",
            }
        ],
    )
    inv_a2 = create_invoice(
        db,
        business_id=business.id,
        direction="RECEIVABLE",
        customer_id=cust_a.id,
        supplier_id=None,
        invoice_number="INV-A-002",
        issue_date=today - timedelta(days=20),
        due_date=today - timedelta(days=5),
        subtotal_paise=3000000,
        tax_paise=0,
        total_paise=3000000,
        status="open",
        source="seed",
        source_ref="seed:inv-a-002",
        notes="January supplies",
        items=[
            {
                "description": "Goods supplied",
                "quantity": 1,
                "expected_unit_price_paise": 3000000,
                "actual_unit_price_paise": 3000000,
                "line_total_paise": 3000000,
                "charge_type": "NORMAL",
            }
        ],
    )

    # Partial payment + delayed payment behavior.
    create_payment(
        db,
        business_id=business.id,
        direction="RECEIVED",
        customer_id=cust_a.id,
        supplier_id=None,
        amount_paise=2000000,
        payment_date=today - timedelta(days=10),
        method="bank_transfer",
        reference="UTR-A-20000",
        status="completed",
        source="seed",
        source_ref="seed:pay-a-001",
        notes="Partial payment after follow-up",
        allocations=[{"invoice_id": inv_a1.id, "amount_paise": 2000000}],
    )

    # Supplier B invoices with repeated "Additional service fee" (discrepancy pattern).
    sup_inv_1 = create_invoice(
        db,
        business_id=business.id,
        direction="PAYABLE",
        customer_id=None,
        supplier_id=supp_b.id,
        invoice_number="SUPB-101",
        issue_date=date(today.year - 1, 12, 15) if today.month < 12 else date(today.year, 1, 15),
        due_date=date(today.year - 1, 12, 30) if today.month < 12 else date(today.year, 1, 30),
        subtotal_paise=1200000,
        tax_paise=0,
        total_paise=1400000,
        status="paid",
        source="seed",
        source_ref="seed:supb-101",
        notes="January invoice with extra fee",
        items=[
            {
                "description": "Raw materials",
                "quantity": 1,
                "expected_unit_price_paise": 1200000,
                "actual_unit_price_paise": 1200000,
                "line_total_paise": 1200000,
                "charge_type": "NORMAL",
            },
            {
                "description": "Additional service fee",
                "quantity": 1,
                "expected_unit_price_paise": 0,
                "actual_unit_price_paise": 200000,
                "line_total_paise": 200000,
                "charge_type": "SERVICE_FEE",
                "is_discrepancy_flag": True,
            },
        ],
    )
    sup_inv_2 = create_invoice(
        db,
        business_id=business.id,
        direction="PAYABLE",
        customer_id=None,
        supplier_id=supp_b.id,
        invoice_number="SUPB-102",
        issue_date=today - timedelta(days=35),
        due_date=today - timedelta(days=20),
        subtotal_paise=1500000,
        tax_paise=0,
        total_paise=1700000,
        status="paid",
        source="seed",
        source_ref="seed:supb-102",
        notes="February invoice with same extra fee",
        items=[
            {
                "description": "Raw materials",
                "quantity": 1,
                "expected_unit_price_paise": 1500000,
                "actual_unit_price_paise": 1500000,
                "line_total_paise": 1500000,
                "charge_type": "NORMAL",
            },
            {
                "description": "Additional service fee",
                "quantity": 1,
                "expected_unit_price_paise": 0,
                "actual_unit_price_paise": 200000,
                "line_total_paise": 200000,
                "charge_type": "SERVICE_FEE",
                "is_discrepancy_flag": True,
            },
        ],
    )
    sup_inv_3 = create_invoice(
        db,
        business_id=business.id,
        direction="PAYABLE",
        customer_id=None,
        supplier_id=supp_b.id,
        invoice_number="SUPB-103",
        issue_date=today - timedelta(days=7),
        due_date=today + timedelta(days=7),
        subtotal_paise=1800000,
        tax_paise=0,
        total_paise=2000000,
        status="open",
        source="seed",
        source_ref="seed:supb-103",
        notes="Current invoice with repeated extra fee",
        items=[
            {
                "description": "Raw materials",
                "quantity": 1,
                "expected_unit_price_paise": 1800000,
                "actual_unit_price_paise": 1800000,
                "line_total_paise": 1800000,
                "charge_type": "NORMAL",
            },
            {
                "description": "Additional service fee",
                "quantity": 1,
                "expected_unit_price_paise": 0,
                "actual_unit_price_paise": 200000,
                "line_total_paise": 200000,
                "charge_type": "SERVICE_FEE",
                "is_discrepancy_flag": True,
            },
        ],
    )

    # Previous dispute on Supplier B (one corrected/credit note outcome).
    dispute = Dispute(
        business_id=business.id,
        invoice_id=sup_inv_1.id,
        customer_id=None,
        supplier_id=supp_b.id,
        reason="Unexpected additional service fee charged without prior approval.",
        disputed_amount_paise=200000,
        status="RESOLVED_CORRECTED",
        opened_at=datetime.combine(sup_inv_1.issue_date + timedelta(days=1), datetime.min.time()),
        resolved_at=datetime.combine(sup_inv_1.issue_date + timedelta(days=5), datetime.min.time()),
        resolution_note="Supplier issued credit note for repeated service fee.",
        outcome_amount_paise=200000,
        source="seed",
        source_ref="seed:dispute-supb-101",
    )
    db.add(dispute)
    db.flush()

    # Financial events (timeline) for the signature scenario.
    e1 = create_financial_event(
        db,
        business_id=business.id,
        event_type="CUSTOMER_INVOICE_ISSUED",
        entity_type="invoice",
        entity_id=inv_a1.id,
        customer_id=cust_a.id,
        invoice_id=inv_a1.id,
        amount_paise=inv_a1.total_paise,
        occurred_at=datetime.combine(inv_a1.issue_date, datetime.min.time()),
        title="Customer A invoice INV-A-001 issued",
        description="Receivable of INR 50,000.00 issued to Customer A.",
        source="seed",
        source_ref="seed:event-inv-a-001-issued",
    )
    e2 = create_financial_event(
        db,
        business_id=business.id,
        event_type="CUSTOMER_PAYMENT_DELAYED",
        entity_type="invoice",
        entity_id=inv_a1.id,
        customer_id=cust_a.id,
        invoice_id=inv_a1.id,
        amount_paise=3000000,
        occurred_at=datetime.combine(today - timedelta(days=2), datetime.min.time()),
        title="Customer A delayed payment",
        description="Customer A has INR 30,000.00 outstanding past due; payment commitment missed previously.",
        source="seed",
        source_ref="seed:event-cust-a-delay",
    )
    e3 = create_financial_event(
        db,
        business_id=business.id,
        event_type="SUPPLIER_PAYMENT_DUE",
        entity_type="invoice",
        entity_id=sup_inv_3.id,
        supplier_id=supp_b.id,
        invoice_id=sup_inv_3.id,
        amount_paise=sup_inv_3.total_paise,
        occurred_at=datetime.combine(today - timedelta(days=1), datetime.min.time()),
        title="Supplier B payment due",
        description="Supplier B invoice SUPB-103 (INR 20,000.00) is due soon.",
        source="seed",
        source_ref="seed:event-supb-due",
    )
    e4 = create_financial_event(
        db,
        business_id=business.id,
        event_type="CASH_SHORTAGE_RISK",
        entity_type="business",
        entity_id=business.id,
        amount_paise=2000000,
        occurred_at=datetime.combine(today - timedelta(days=1, hours=-2), datetime.min.time()),
        title="Potential cash shortage identified",
        description="Overdue receivables may limit ability to pay Supplier B on time.",
        source="seed",
        source_ref="seed:event-cash-shortage",
        verification_status="inferred",
    )
    e5 = create_financial_event(
        db,
        business_id=business.id,
        event_type="SUPPLIER_CHARGE_DISCREPANCY",
        entity_type="invoice",
        entity_id=sup_inv_3.id,
        supplier_id=supp_b.id,
        invoice_id=sup_inv_3.id,
        amount_paise=200000,
        occurred_at=datetime.combine(sup_inv_3.issue_date, datetime.min.time()),
        title="Repeated supplier service fee detected",
        description="Supplier B charged an additional service fee of INR 2,000.00; similar charge appeared on prior invoices.",
        source="seed",
        source_ref="seed:event-supb-discrepancy",
    )

    # Relationships: confirmed where evidenced; possible where only temporal/contextual.
    create_event_relationship(
        db,
        business_id=business.id,
        from_event_id=e2.id,
        to_event_id=e4.id,
        relationship_type="MAY_CONTRIBUTE_TO",
        confidence_label="POSSIBLE_DEPENDENCY",
        evidence_text="Customer A overdue balance increased while Supplier B obligation is due; cash impact inferred from balances, not explicitly confirmed.",
        evidence_source_ref="seed:event-cust-a-delay",
        created_by="SYSTEM",
    )
    create_event_relationship(
        db,
        business_id=business.id,
        from_event_id=e4.id,
        to_event_id=e3.id,
        relationship_type="MAY_DELAY_PAYMENT_TO",
        confidence_label="POSSIBLE_DEPENDENCY",
        evidence_text="Potential cash shortage may delay Supplier B payment; no actual supplier payment delay recorded yet.",
        evidence_source_ref="seed:event-cash-shortage",
        created_by="SYSTEM",
    )

    return {
        "seeded": True,
        "business_id": business.id,
        "other_business_id": other_business.id,
        "demo_user_email": DEMO_USER_EMAIL,
        "customer_a_id": cust_a.id,
        "supplier_b_id": supp_b.id,
        "dispute_id": dispute.id,
    }
