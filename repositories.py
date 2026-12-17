from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from models import (
    AuditEvent,
    Business,
    Customer,
    Delivery,
    Dispute,
    EventRelationship,
    FinancialEvent,
    IngestionBatch,
    Interaction,
    Invoice,
    InvoiceItem,
    Payment,
    PaymentAllocation,
    Supplier,
    utcnow,
)


class TenantAccessError(PermissionError):
    pass


def paise_to_rupees(paise: int) -> str:
    # Deterministic formatting only; calculations remain integer paise.
    sign = "-" if paise < 0 else ""
    value = abs(paise)
    rupees, remainder = divmod(value, 100)
    return f"{sign}INR {rupees}.{remainder:02d}"


def validate_invoice_counterparty(*, direction: str, customer_id: int | None, supplier_id: int | None) -> None:
    if direction == "RECEIVABLE":
        if customer_id is None or supplier_id is not None:
            raise ValueError("RECEIVABLE invoice must have customer_id and no supplier_id")
        return
    if direction == "PAYABLE":
        if supplier_id is None or customer_id is not None:
            raise ValueError("PAYABLE invoice must have supplier_id and no customer_id")
        return
    raise ValueError("Invalid invoice direction")


def validate_payment_counterparty(*, direction: str, customer_id: int | None, supplier_id: int | None) -> None:
    if direction == "RECEIVED":
        if customer_id is None or supplier_id is not None:
            raise ValueError("RECEIVED payment must have customer_id and no supplier_id")
        return
    if direction == "PAID":
        if supplier_id is None or customer_id is not None:
            raise ValueError("PAID payment must have supplier_id and no customer_id")
        return
    raise ValueError("Invalid payment direction")


def get_business(db: Session, business_id: int) -> Business:
    business = db.get(Business, business_id)
    if not business:
        raise LookupError("Business not found")
    return business


def get_customer(db: Session, *, business_id: int, customer_id: int) -> Customer:
    obj = db.get(Customer, customer_id)
    if not obj or obj.business_id != business_id:
        raise TenantAccessError("Customer not found for business")
    return obj


def get_supplier(db: Session, *, business_id: int, supplier_id: int) -> Supplier:
    obj = db.get(Supplier, supplier_id)
    if not obj or obj.business_id != business_id:
        raise TenantAccessError("Supplier not found for business")
    return obj


def get_invoice(db: Session, *, business_id: int, invoice_id: int) -> Invoice:
    obj = db.get(Invoice, invoice_id)
    if not obj or obj.business_id != business_id:
        raise TenantAccessError("Invoice not found for business")
    return obj


def create_customer(db: Session, *, business_id: int, **data) -> Customer:
    get_business(db, business_id)
    obj = Customer(business_id=business_id, **data)
    db.add(obj)
    db.flush()
    return obj


def create_supplier(db: Session, *, business_id: int, **data) -> Supplier:
    get_business(db, business_id)
    obj = Supplier(business_id=business_id, **data)
    db.add(obj)
    db.flush()
    return obj


def list_customers(db: Session, *, business_id: int) -> list[Customer]:
    return list(db.scalars(select(Customer).where(Customer.business_id == business_id).order_by(Customer.name)))


def list_suppliers(db: Session, *, business_id: int) -> list[Supplier]:
    return list(db.scalars(select(Supplier).where(Supplier.business_id == business_id).order_by(Supplier.name)))


def create_invoice(db: Session, *, business_id: int, items: list[dict] | None = None, **data) -> Invoice:
    get_business(db, business_id)
    validate_invoice_counterparty(
        direction=data["direction"], customer_id=data.get("customer_id"), supplier_id=data.get("supplier_id")
    )
    if data.get("customer_id") is not None:
        get_customer(db, business_id=business_id, customer_id=data["customer_id"])
    if data.get("supplier_id") is not None:
        get_supplier(db, business_id=business_id, supplier_id=data["supplier_id"])

    obj = Invoice(business_id=business_id, **data)
    db.add(obj)
    db.flush()

    for item in items or []:
        db.add(InvoiceItem(business_id=business_id, invoice_id=obj.id, **item))
    db.flush()
    return obj


def list_invoices(
    db: Session,
    *,
    business_id: int,
    direction: str | None = None,
    customer_id: int | None = None,
    supplier_id: int | None = None,
) -> list[Invoice]:
    stmt: Select[tuple[Invoice]] = select(Invoice).where(Invoice.business_id == business_id)
    if direction:
        stmt = stmt.where(Invoice.direction == direction)
    if customer_id is not None:
        stmt = stmt.where(Invoice.customer_id == customer_id)
    if supplier_id is not None:
        stmt = stmt.where(Invoice.supplier_id == supplier_id)
    stmt = stmt.order_by(Invoice.due_date.desc(), Invoice.id.desc())
    return list(db.scalars(stmt))


def invoice_allocated_paise(db: Session, *, business_id: int, invoice_id: int) -> int:
    # Scoped by business_id to prevent cross-tenant aggregation.
    stmt = (
        select(func.coalesce(func.sum(PaymentAllocation.amount_paise), 0))
        .select_from(PaymentAllocation)
        .join(Invoice, Invoice.id == PaymentAllocation.invoice_id)
        .where(PaymentAllocation.business_id == business_id)
        .where(PaymentAllocation.invoice_id == invoice_id)
        .where(Invoice.business_id == business_id)
    )
    return int(db.scalar(stmt) or 0)


def invoice_outstanding_paise(db: Session, *, business_id: int, invoice_id: int) -> int:
    invoice = get_invoice(db, business_id=business_id, invoice_id=invoice_id)
    allocated = invoice_allocated_paise(db, business_id=business_id, invoice_id=invoice_id)
    # Credit notes/approved adjustments can be modeled as negative/adjustment lines or dedicated adjustment rows later.
    # Phase 1 uses explicit total - allocated (integer paise) as deterministic baseline.
    outstanding = invoice.total_paise - allocated
    return outstanding if outstanding > 0 else 0


def invoice_paid_paise(db: Session, *, business_id: int, invoice_id: int) -> int:
    invoice = get_invoice(db, business_id=business_id, invoice_id=invoice_id)
    allocated = invoice_allocated_paise(db, business_id=business_id, invoice_id=invoice_id)
    return min(allocated, invoice.total_paise)


def compute_invoice_status(*, total_paise: int, allocated_paise: int, due_date: date, today: date) -> str:
    outstanding = total_paise - allocated_paise
    if outstanding <= 0:
        return "paid"
    if due_date < today:
        return "overdue"
    if allocated_paise > 0:
        return "partially_paid"
    return "open"


def effective_invoice_status(invoice: Invoice, *, allocated_paise: int, today: date | None = None) -> str:
    """Authoritative display/status logic.

    - Paid invoices are never overdue.
    - Overdue is determined by outstanding balance + due date + current business date.
    - Disputed/void are preserved as explicit business states.
    """
    today = today or date.today()
    if invoice.status in {"void", "disputed"}:
        return invoice.status
    return compute_invoice_status(
        total_paise=invoice.total_paise,
        allocated_paise=allocated_paise,
        due_date=invoice.due_date,
        today=today,
    )


def refresh_invoice_status(db: Session, *, business_id: int, invoice_id: int, today: date | None = None) -> Invoice:
    invoice = get_invoice(db, business_id=business_id, invoice_id=invoice_id)
    today = today or date.today()
    allocated = invoice_allocated_paise(db, business_id=business_id, invoice_id=invoice_id)
    if invoice.status != "disputed":
        invoice.status = compute_invoice_status(
            total_paise=invoice.total_paise,
            allocated_paise=allocated,
            due_date=invoice.due_date,
            today=today,
        )
    db.flush()
    return invoice


def create_payment(db: Session, *, business_id: int, allocations: list[dict] | None = None, **data) -> Payment:
    get_business(db, business_id)
    validate_payment_counterparty(
        direction=data["direction"], customer_id=data.get("customer_id"), supplier_id=data.get("supplier_id")
    )
    if data.get("customer_id") is not None:
        get_customer(db, business_id=business_id, customer_id=data["customer_id"])
    if data.get("supplier_id") is not None:
        get_supplier(db, business_id=business_id, supplier_id=data["supplier_id"])

    payment = Payment(business_id=business_id, **data)
    db.add(payment)
    db.flush()

    alloc_total = 0
    for alloc in allocations or []:
        invoice = get_invoice(db, business_id=business_id, invoice_id=alloc["invoice_id"])
        # Enforce counterparty/direction match.
        if payment.direction == "RECEIVED":
            if invoice.direction != "RECEIVABLE" or invoice.customer_id != payment.customer_id:
                raise ValueError("RECEIVED payment allocation must target a RECEIVABLE invoice for the same customer")
        else:
            if invoice.direction != "PAYABLE" or invoice.supplier_id != payment.supplier_id:
                raise ValueError("PAID payment allocation must target a PAYABLE invoice for the same supplier")
        amount = int(alloc["amount_paise"])
        alloc_total += amount
        db.add(PaymentAllocation(business_id=business_id, payment_id=payment.id, invoice_id=invoice.id, amount_paise=amount))

    if alloc_total > payment.amount_paise:
        raise ValueError("Allocated amount exceeds payment amount")

    db.flush()
    for alloc in allocations or []:
        refresh_invoice_status(db, business_id=business_id, invoice_id=alloc["invoice_id"], today=payment.payment_date)
    return payment


@dataclass(frozen=True)
class MoneyTotals:
    receivables_paise: int
    payables_paise: int
    overdue_receivables_paise: int
    overdue_payables_paise: int


def compute_money_totals(db: Session, *, business_id: int, today: date | None = None) -> MoneyTotals:
    today = today or date.today()
    invoices = list_invoices(db, business_id=business_id)
    receivables = 0
    payables = 0
    overdue_receivables = 0
    overdue_payables = 0
    for inv in invoices:
        outstanding = invoice_outstanding_paise(db, business_id=business_id, invoice_id=inv.id)
        if inv.direction == "RECEIVABLE":
            receivables += outstanding
            if outstanding > 0 and inv.due_date < today:
                overdue_receivables += outstanding
        elif inv.direction == "PAYABLE":
            payables += outstanding
            if outstanding > 0 and inv.due_date < today:
                overdue_payables += outstanding
    return MoneyTotals(
        receivables_paise=receivables,
        payables_paise=payables,
        overdue_receivables_paise=overdue_receivables,
        overdue_payables_paise=overdue_payables,
    )


def get_customer_payment_history(db: Session, *, business_id: int, customer_id: int, today: date | None = None) -> dict:
    today = today or date.today()
    get_customer(db, business_id=business_id, customer_id=customer_id)
    invoices = list_invoices(db, business_id=business_id, direction="RECEIVABLE", customer_id=customer_id)
    payments = list(
        db.scalars(
            select(Payment)
            .where(Payment.business_id == business_id, Payment.customer_id == customer_id)
            .order_by(Payment.payment_date.desc())
        )
    )
    rows = []
    for inv in invoices:
        allocated = invoice_allocated_paise(db, business_id=business_id, invoice_id=inv.id)
        status = effective_invoice_status(inv, allocated_paise=allocated, today=today)
        rows.append(
            {
                "invoice_id": inv.id,
                "invoice_number": inv.invoice_number,
                "issue_date": inv.issue_date,
                "due_date": inv.due_date,
                "total_paise": inv.total_paise,
                "paid_paise": min(allocated, inv.total_paise),
                "outstanding_paise": max(inv.total_paise - allocated, 0),
                "status": status,
            }
        )
    return {
        "customer_id": customer_id,
        "invoices": rows,
        "payments": [
            {
                "payment_id": p.id,
                "payment_date": p.payment_date,
                "amount_paise": p.amount_paise,
                "reference": p.reference,
                "status": p.status,
            }
            for p in payments
        ],
    }


def get_supplier_invoice_history(db: Session, *, business_id: int, supplier_id: int, today: date | None = None) -> dict:
    today = today or date.today()
    get_supplier(db, business_id=business_id, supplier_id=supplier_id)
    invoices = list_invoices(db, business_id=business_id, direction="PAYABLE", supplier_id=supplier_id)
    rows = []
    for inv in invoices:
        allocated = invoice_allocated_paise(db, business_id=business_id, invoice_id=inv.id)
        status = effective_invoice_status(inv, allocated_paise=allocated, today=today)
        rows.append(
            {
                "invoice_id": inv.id,
                "invoice_number": inv.invoice_number,
                "issue_date": inv.issue_date,
                "due_date": inv.due_date,
                "total_paise": inv.total_paise,
                "paid_paise": min(allocated, inv.total_paise),
                "outstanding_paise": max(inv.total_paise - allocated, 0),
                "status": status,
                "items": [
                    {
                        "description": item.description,
                        "quantity": item.quantity,
                        "expected_unit_price_paise": item.expected_unit_price_paise,
                        "actual_unit_price_paise": item.actual_unit_price_paise,
                        "line_total_paise": item.line_total_paise,
                        "charge_type": item.charge_type,
                        "is_discrepancy_flag": item.is_discrepancy_flag,
                    }
                    for item in inv.items
                ],
            }
        )
    return {"supplier_id": supplier_id, "invoices": rows}


def create_financial_event(db: Session, *, business_id: int, **data) -> FinancialEvent:
    get_business(db, business_id)
    event = FinancialEvent(business_id=business_id, **data)
    db.add(event)
    db.flush()
    return event


def list_financial_events(
    db: Session,
    *,
    business_id: int,
    customer_id: int | None = None,
    supplier_id: int | None = None,
    event_type: str | None = None,
) -> list[FinancialEvent]:
    stmt = select(FinancialEvent).where(FinancialEvent.business_id == business_id)
    if customer_id is not None:
        stmt = stmt.where(FinancialEvent.customer_id == customer_id)
    if supplier_id is not None:
        stmt = stmt.where(FinancialEvent.supplier_id == supplier_id)
    if event_type:
        stmt = stmt.where(FinancialEvent.event_type == event_type)
    stmt = stmt.order_by(FinancialEvent.occurred_at.desc(), FinancialEvent.id.desc())
    return list(db.scalars(stmt))


def list_payments(db: Session, *, business_id: int) -> list[Payment]:
    return list(db.scalars(select(Payment).where(Payment.business_id == business_id).order_by(Payment.payment_date.desc(), Payment.id.desc())))


def list_disputes(db: Session, *, business_id: int) -> list[Dispute]:
    return list(db.scalars(select(Dispute).where(Dispute.business_id == business_id).order_by(Dispute.opened_at.desc(), Dispute.id.desc())))


def list_deliveries(db: Session, *, business_id: int) -> list[Delivery]:
    return list(db.scalars(select(Delivery).where(Delivery.business_id == business_id).order_by(Delivery.promised_date.desc().nullslast(), Delivery.id.desc())))


def create_event_relationship(
    db: Session,
    *,
    business_id: int,
    from_event_id: int,
    to_event_id: int,
    relationship_type: str,
    confidence_label: str,
    evidence_text: str,
    evidence_source_ref: str | None = None,
    created_by: str = "SYSTEM",
) -> EventRelationship:
    if confidence_label not in {"CONFIRMED", "POSSIBLE_DEPENDENCY", "UNRELATED"}:
        raise ValueError("Invalid confidence_label")
    from_event = db.get(FinancialEvent, from_event_id)
    to_event = db.get(FinancialEvent, to_event_id)
    if not from_event or from_event.business_id != business_id:
        raise TenantAccessError("from_event not found for business")
    if not to_event or to_event.business_id != business_id:
        raise TenantAccessError("to_event not found for business")
    rel = EventRelationship(
        business_id=business_id,
        from_event_id=from_event_id,
        to_event_id=to_event_id,
        relationship_type=relationship_type,
        confidence_label=confidence_label,
        evidence_text=evidence_text,
        evidence_source_ref=evidence_source_ref,
        created_by=created_by,
    )
    db.add(rel)
    db.flush()
    return rel


def list_event_relationships(db: Session, *, business_id: int) -> list[EventRelationship]:
    stmt = (
        select(EventRelationship)
        .where(EventRelationship.business_id == business_id)
        .order_by(EventRelationship.created_at.asc(), EventRelationship.id.asc())
    )
    return list(db.scalars(stmt))


def detect_repeated_supplier_charges(
    db: Session,
    *,
    business_id: int,
    supplier_id: int,
    min_occurrences: int = 2,
) -> list[dict]:
    """Deterministic discrepancy detector for repeated suspicious supplier charges.

    Focuses on non-normal charges (e.g. SERVICE_FEE/ADJUSTMENT/OTHER) or lines
    explicitly flagged as discrepancies. Repeated normal material lines are not
    treated as discrepancies by themselves.
    """
    get_supplier(db, business_id=business_id, supplier_id=supplier_id)
    stmt = (
        select(
            InvoiceItem.description,
            InvoiceItem.charge_type,
            InvoiceItem.actual_unit_price_paise,
            InvoiceItem.line_total_paise,
            func.count(InvoiceItem.id).label("occurrences"),
            func.min(Invoice.issue_date).label("first_seen"),
            func.max(Invoice.issue_date).label("last_seen"),
        )
        .join(Invoice, Invoice.id == InvoiceItem.invoice_id)
        .where(Invoice.business_id == business_id)
        .where(Invoice.supplier_id == supplier_id)
        .where(Invoice.direction == "PAYABLE")
        .where((InvoiceItem.charge_type != "NORMAL") | (InvoiceItem.is_discrepancy_flag.is_(True)))
        .group_by(
            InvoiceItem.description,
            InvoiceItem.charge_type,
            InvoiceItem.actual_unit_price_paise,
            InvoiceItem.line_total_paise,
        )
        .having(func.count(InvoiceItem.id) >= min_occurrences)
        .order_by(func.count(InvoiceItem.id).desc(), func.max(Invoice.issue_date).desc())
    )
    rows = db.execute(stmt).all()
    findings: list[dict] = []
    for row in rows:
        findings.append(
            {
                "supplier_id": supplier_id,
                "description": row.description,
                "charge_type": row.charge_type,
                "amount_paise": int(row.line_total_paise),
                "occurrences": int(row.occurrences),
                "first_seen": row.first_seen,
                "last_seen": row.last_seen,
                "evidence": (
                    f"Charge '{row.description}' ({row.charge_type}) for {paise_to_rupees(int(row.line_total_paise))} "
                    f"appeared {int(row.occurrences)} times for supplier {supplier_id} between {row.first_seen} and {row.last_seen}."
                ),
                "classification": "POTENTIAL_DISCREPANCY",
            }
        )
    return findings

def get_payment(db: Session, *, business_id: int, payment_id: int) -> Payment:
    obj = db.get(Payment, payment_id)
    if not obj or obj.business_id != business_id:
        raise TenantAccessError("Payment not found for business")
    return obj


def get_dispute(db: Session, *, business_id: int, dispute_id: int) -> Dispute:
    obj = db.get(Dispute, dispute_id)
    if not obj or obj.business_id != business_id:
        raise TenantAccessError("Dispute not found for business")
    return obj


def get_delivery(db: Session, *, business_id: int, delivery_id: int):
    from models import Delivery
    obj = db.get(Delivery, delivery_id)
    if not obj or obj.business_id != business_id:
        raise TenantAccessError("Delivery not found for business")
    return obj


def get_customer_payment_intelligence(db: Session, *, business_id: int, customer_id: int, today: date | None = None) -> dict:
    today = today or date.today()
    base = get_customer_payment_history(db, business_id=business_id, customer_id=customer_id, today=today)
    invoices = list_invoices(db, business_id=business_id, direction="RECEIVABLE", customer_id=customer_id)
    total_invoiced = sum(inv.total_paise for inv in invoices)
    total_paid = 0
    outstanding = 0
    overdue_rows = []
    partial_rows = []
    for row in base["invoices"]:
        total_paid += int(row["paid_paise"])
        outstanding += int(row["outstanding_paise"])
        if row["due_date"] < today and int(row["outstanding_paise"]) > 0:
            overdue_rows.append(row)
        if 0 < int(row["paid_paise"]) < int(row["total_paise"]):
            partial_rows.append(row)

    from models import Interaction
    interactions = list(db.scalars(
        select(Interaction)
        .where(Interaction.business_id == business_id, Interaction.customer_id == customer_id)
        .order_by(Interaction.occurred_at.desc(), Interaction.id.desc())
    ))
    promises = []
    missed_promises = []
    followups = []
    for i in interactions:
        item = {
            "id": i.id,
            "type": i.interaction_type,
            "summary": i.summary,
            "occurred_at": i.occurred_at,
            "promised_date": i.promised_date,
            "promised_amount_paise": i.promised_amount_paise,
            "outcome": i.outcome,
            "invoice_id": i.invoice_id,
        }
        if i.interaction_type == "PROMISE":
            promises.append(item)
            if (i.outcome or "").lower() == "missed":
                missed_promises.append(item)
        if i.interaction_type in {"FOLLOW_UP", "CALL", "EMAIL", "DISPUTE_NOTE"}:
            followups.append(item)

    disputes = list(db.scalars(
        select(Dispute)
        .where(Dispute.business_id == business_id, Dispute.customer_id == customer_id)
        .order_by(Dispute.opened_at.desc())
    ))
    dispute_rows = [
        {
            "id": d.id,
            "invoice_id": d.invoice_id,
            "status": d.status,
            "reason": d.reason,
            "disputed_amount_paise": d.disputed_amount_paise,
            "opened_at": d.opened_at,
            "resolved_at": d.resolved_at,
            "resolution_note": d.resolution_note,
        }
        for d in disputes
    ]
    return {
        **base,
        "summary": {
            "total_invoiced_paise": total_invoiced,
            "total_paid_paise": total_paid,
            "outstanding_paise": outstanding,
            "overdue_invoice_count": len(overdue_rows),
            "overdue_amount_paise": sum(int(r["outstanding_paise"]) for r in overdue_rows),
            "partial_payment_count": len(partial_rows),
            "promise_count": len(promises),
            "missed_promise_count": len(missed_promises),
        },
        "overdue_invoices": overdue_rows,
        "partial_payments": partial_rows,
        "promises": promises,
        "missed_promises": missed_promises,
        "followups": followups,
        "disputes": dispute_rows,
    }


def get_supplier_intelligence(db: Session, *, business_id: int, supplier_id: int, today: date | None = None) -> dict:
    today = today or date.today()
    base = get_supplier_invoice_history(db, business_id=business_id, supplier_id=supplier_id, today=today)
    invoices = list_invoices(db, business_id=business_id, direction="PAYABLE", supplier_id=supplier_id)
    total_invoiced = sum(inv.total_paise for inv in invoices)
    total_paid = sum(invoice_paid_paise(db, business_id=business_id, invoice_id=inv.id) for inv in invoices)
    outstanding = sum(invoice_outstanding_paise(db, business_id=business_id, invoice_id=inv.id) for inv in invoices)

    price_observations = []
    for inv in invoices:
        for item in inv.items:
            if item.expected_unit_price_paise is None:
                continue
            if item.actual_unit_price_paise != item.expected_unit_price_paise:
                price_observations.append({
                    "invoice_id": inv.id,
                    "invoice_number": inv.invoice_number,
                    "description": item.description,
                    "expected_unit_price_paise": item.expected_unit_price_paise,
                    "actual_unit_price_paise": item.actual_unit_price_paise,
                    "delta_paise": item.actual_unit_price_paise - item.expected_unit_price_paise,
                    "line_total_paise": item.line_total_paise,
                    "evidence": "Actual unit price differs from expected unit price recorded on the invoice line.",
                })

    payments = list(db.scalars(
        select(Payment).where(Payment.business_id == business_id, Payment.supplier_id == supplier_id).order_by(Payment.payment_date.desc())
    ))
    from models import Delivery
    deliveries = list(db.scalars(
        select(Delivery).where(Delivery.business_id == business_id, Delivery.supplier_id == supplier_id).order_by(Delivery.promised_date.desc().nullslast(), Delivery.id.desc())
    ))
    disputes = list(db.scalars(
        select(Dispute).where(Dispute.business_id == business_id, Dispute.supplier_id == supplier_id).order_by(Dispute.opened_at.desc())
    ))
    return {
        **base,
        "summary": {
            "total_invoiced_paise": total_invoiced,
            "total_paid_paise": total_paid,
            "outstanding_paise": outstanding,
            "invoice_count": len(invoices),
        },
        "repeated_charges": detect_repeated_supplier_charges(db, business_id=business_id, supplier_id=supplier_id),
        "price_observations": price_observations,
        "payments": [
            {"payment_id": p.id, "payment_date": p.payment_date, "amount_paise": p.amount_paise, "reference": p.reference, "status": p.status}
            for p in payments
        ],
        "deliveries": [
            {"id": d.id, "promised_date": d.promised_date, "actual_date": d.actual_date, "status": d.status, "related_invoice_id": d.related_invoice_id, "notes": d.notes}
            for d in deliveries
        ],
        "disputes": [
            {"id": d.id, "invoice_id": d.invoice_id, "status": d.status, "reason": d.reason, "disputed_amount_paise": d.disputed_amount_paise, "opened_at": d.opened_at, "resolved_at": d.resolved_at, "resolution_note": d.resolution_note, "outcome_amount_paise": d.outcome_amount_paise}
            for d in disputes
        ],
    }


def record_payment_outcome(db: Session, *, business_id: int, payment_id: int, outcome: str, notes: str | None = None, occurred_at: datetime | None = None, evidence_source_ref: str | None = None) -> FinancialEvent:
    payment = get_payment(db, business_id=business_id, payment_id=payment_id)
    occurred_at = occurred_at or utcnow()
    event = create_financial_event(
        db,
        business_id=business_id,
        event_type="PAYMENT_OUTCOME_RECORDED",
        entity_type="payment",
        entity_id=payment.id,
        customer_id=payment.customer_id,
        supplier_id=payment.supplier_id,
        payment_id=payment.id,
        amount_paise=payment.amount_paise,
        occurred_at=occurred_at,
        title=f"Payment outcome recorded: {outcome}",
        description=notes or f"Outcome '{outcome}' recorded for payment {payment.id}.",
        source="user",
        source_ref=evidence_source_ref,
        verification_status="verified",
    )
    return event


def record_dispute_outcome(db: Session, *, business_id: int, dispute_id: int, outcome: str, notes: str | None = None, occurred_at: datetime | None = None, evidence_source_ref: str | None = None, resolved_amount_paise: int | None = None) -> FinancialEvent:
    dispute = get_dispute(db, business_id=business_id, dispute_id=dispute_id)
    occurred_at = occurred_at or utcnow()
    dispute.status = outcome
    dispute.resolved_at = occurred_at
    if notes:
        dispute.resolution_note = notes
    if resolved_amount_paise is not None:
        dispute.outcome_amount_paise = resolved_amount_paise
    db.flush()
    event = create_financial_event(
        db,
        business_id=business_id,
        event_type="DISPUTE_OUTCOME_RECORDED",
        entity_type="dispute",
        entity_id=dispute.id,
        customer_id=dispute.customer_id,
        supplier_id=dispute.supplier_id,
        invoice_id=dispute.invoice_id,
        dispute_id=dispute.id,
        amount_paise=dispute.outcome_amount_paise if dispute.outcome_amount_paise is not None else dispute.disputed_amount_paise,
        occurred_at=occurred_at,
        title=f"Dispute outcome recorded: {outcome}",
        description=notes or f"Outcome '{outcome}' recorded for dispute {dispute.id}.",
        source="user",
        source_ref=evidence_source_ref,
        verification_status="verified",
    )
    return event


def record_delivery_outcome(db: Session, *, business_id: int, delivery_id: int, outcome: str, actual_date: date | None = None, notes: str | None = None, occurred_at: datetime | None = None, evidence_source_ref: str | None = None) -> FinancialEvent:
    delivery = get_delivery(db, business_id=business_id, delivery_id=delivery_id)
    occurred_at = occurred_at or utcnow()
    delivery.status = outcome
    if actual_date is not None:
        delivery.actual_date = actual_date
    if notes:
        delivery.notes = notes
    db.flush()
    event = create_financial_event(
        db,
        business_id=business_id,
        event_type="DELIVERY_OUTCOME_RECORDED",
        entity_type="delivery",
        entity_id=delivery.id,
        supplier_id=delivery.supplier_id,
        invoice_id=delivery.related_invoice_id,
        delivery_id=delivery.id,
        occurred_at=occurred_at,
        title=f"Delivery outcome recorded: {outcome}",
        description=notes or f"Outcome '{outcome}' recorded for delivery {delivery.id}.",
        source="user",
        source_ref=evidence_source_ref,
        verification_status="verified",
    )
    return event


def dashboard_summary(db: Session, *, business_id: int, today: date | None = None) -> dict:
    today = today or date.today()
    totals = compute_money_totals(db, business_id=business_id, today=today)
    customer_rows = []
    for c in list_customers(db, business_id=business_id):
        hist = get_customer_payment_intelligence(db, business_id=business_id, customer_id=c.id, today=today)
        if hist["summary"]["outstanding_paise"] > 0:
            customer_rows.append({
                "customer_id": c.id,
                "name": c.name,
                "outstanding_paise": hist["summary"]["outstanding_paise"],
                "overdue_amount_paise": hist["summary"]["overdue_amount_paise"],
                "missed_promise_count": hist["summary"]["missed_promise_count"],
            })
    supplier_rows = []
    repeated_charge_alerts = []
    from models import Delivery
    for s in list_suppliers(db, business_id=business_id):
        sup = get_supplier_intelligence(db, business_id=business_id, supplier_id=s.id, today=today)
        if sup["summary"]["outstanding_paise"] > 0:
            supplier_rows.append({"supplier_id": s.id, "name": s.name, "outstanding_paise": sup["summary"]["outstanding_paise"]})
        for finding in sup["repeated_charges"]:
            repeated_charge_alerts.append({"supplier_id": s.id, "supplier_name": s.name, **finding})

    delayed_deliveries = list(db.scalars(
        select(Delivery).where(Delivery.business_id == business_id, Delivery.status == "delayed").order_by(Delivery.promised_date.desc().nullslast())
    ))
    recent_events = list(db.scalars(
        select(FinancialEvent).where(FinancialEvent.business_id == business_id).order_by(FinancialEvent.occurred_at.desc(), FinancialEvent.id.desc()).limit(10)
    ))
    return {
        "business_id": business_id,
        "receivables_paise": totals.receivables_paise,
        "payables_paise": totals.payables_paise,
        "overdue_receivables_paise": totals.overdue_receivables_paise,
        "overdue_payables_paise": totals.overdue_payables_paise,
        "customers_with_outstanding": sorted(customer_rows, key=lambda r: r["outstanding_paise"], reverse=True),
        "suppliers_with_outstanding": sorted(supplier_rows, key=lambda r: r["outstanding_paise"], reverse=True),
        "recent_events": [
            {"id": e.id, "event_type": e.event_type, "title": e.title, "occurred_at": e.occurred_at, "amount_paise": e.amount_paise, "customer_id": e.customer_id, "supplier_id": e.supplier_id}
            for e in recent_events
        ],
        "repeated_charge_alerts": repeated_charge_alerts,
        "delivery_delays": [
            {"id": d.id, "supplier_id": d.supplier_id, "promised_date": d.promised_date, "actual_date": d.actual_date, "status": d.status, "notes": d.notes}
            for d in delayed_deliveries
        ],
    }


def record_audit_event(
    db: Session,
    *,
    business_id: int,
    actor_user_id: int | None,
    action: str,
    entity_type: str,
    entity_id: int | None = None,
    details: dict | None = None,
) -> AuditEvent:
    import json

    ev = AuditEvent(
        business_id=business_id,
        actor_user_id=actor_user_id,
        action=action[:100],
        entity_type=entity_type[:50],
        entity_id=entity_id,
        details_json=json.dumps(details, default=str) if details is not None else None,
    )
    db.add(ev)
    db.flush()
    return ev


def list_audit_events(db: Session, *, business_id: int, limit: int = 100) -> list[AuditEvent]:
    stmt = (
        select(AuditEvent)
        .where(AuditEvent.business_id == business_id)
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(max(1, min(limit, 500)))
    )
    return list(db.scalars(stmt))


def list_ingestion_batches(db: Session, *, business_id: int, limit: int = 50) -> list[IngestionBatch]:
    stmt = (
        select(IngestionBatch)
        .where(IngestionBatch.business_id == business_id)
        .order_by(IngestionBatch.started_at.desc(), IngestionBatch.id.desc())
        .limit(max(1, min(limit, 200)))
    )
    return list(db.scalars(stmt))


def get_ingestion_batch(db: Session, *, business_id: int, batch_id: int) -> IngestionBatch:
    obj = db.get(IngestionBatch, batch_id)
    if not obj or obj.business_id != business_id:
        raise TenantAccessError("Ingestion batch not found for business")
    return obj
