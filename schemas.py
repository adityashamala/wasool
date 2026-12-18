from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


Direction = Literal["RECEIVABLE", "PAYABLE"]
PaymentDirection = Literal["RECEIVED", "PAID"]
ConfidenceLabel = Literal["CONFIRMED", "POSSIBLE_DEPENDENCY", "UNRELATED"]


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class BusinessOut(ORMModel):
    id: int
    name: str


class CustomerCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    external_ref: str | None = None
    email: str | None = None
    phone: str | None = None


class CustomerOut(ORMModel):
    id: int
    business_id: int
    external_ref: str | None
    name: str
    email: str | None
    phone: str | None


class SupplierCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    external_ref: str | None = None
    email: str | None = None
    phone: str | None = None


class SupplierOut(ORMModel):
    id: int
    business_id: int
    external_ref: str | None
    name: str
    email: str | None
    phone: str | None


class InvoiceItemCreate(BaseModel):
    description: str = Field(min_length=1, max_length=300)
    quantity: int = Field(default=1, gt=0)
    expected_unit_price_paise: int | None = Field(default=None, ge=0)
    actual_unit_price_paise: int = Field(ge=0)
    line_total_paise: int = Field(ge=0)
    charge_type: str = "NORMAL"
    is_discrepancy_flag: bool = False
    source_ref: str | None = None


class InvoiceCreate(BaseModel):
    direction: Direction
    customer_id: int | None = None
    supplier_id: int | None = None
    invoice_number: str = Field(min_length=1, max_length=100)
    issue_date: date
    due_date: date
    currency: str = "INR"
    subtotal_paise: int = Field(ge=0)
    tax_paise: int = Field(ge=0)
    total_paise: int = Field(ge=0)
    status: str = "open"
    source: str = "manual"
    source_ref: str | None = None
    verification_status: str = "verified"
    notes: str | None = None
    items: list[InvoiceItemCreate] = Field(default_factory=list)


class InvoiceItemOut(ORMModel):
    id: int
    description: str
    quantity: int
    expected_unit_price_paise: int | None
    actual_unit_price_paise: int
    line_total_paise: int
    charge_type: str
    is_discrepancy_flag: bool


class InvoiceOut(ORMModel):
    id: int
    business_id: int
    direction: Direction
    customer_id: int | None
    supplier_id: int | None
    invoice_number: str
    issue_date: date
    due_date: date
    currency: str
    subtotal_paise: int
    tax_paise: int
    total_paise: int
    status: str
    source: str
    source_ref: str | None
    verification_status: str
    notes: str | None
    items: list[InvoiceItemOut] = []


class PaymentAllocationCreate(BaseModel):
    invoice_id: int
    amount_paise: int = Field(gt=0)


class PaymentCreate(BaseModel):
    direction: PaymentDirection
    customer_id: int | None = None
    supplier_id: int | None = None
    amount_paise: int = Field(gt=0)
    payment_date: date
    method: str = "bank_transfer"
    reference: str | None = None
    status: str = "completed"
    source: str = "manual"
    source_ref: str | None = None
    notes: str | None = None
    allocations: list[PaymentAllocationCreate] = Field(default_factory=list)


class PaymentOut(ORMModel):
    id: int
    business_id: int
    direction: PaymentDirection
    customer_id: int | None
    supplier_id: int | None
    amount_paise: int
    payment_date: date
    method: str
    reference: str | None
    status: str
    source_ref: str | None


class FinancialEventOut(ORMModel):
    id: int
    business_id: int
    event_type: str
    entity_type: str
    entity_id: int | None
    customer_id: int | None
    supplier_id: int | None
    invoice_id: int | None
    payment_id: int | None
    amount_paise: int | None
    occurred_at: datetime
    title: str
    description: str | None
    verification_status: str


class EventRelationshipOut(ORMModel):
    id: int
    business_id: int
    from_event_id: int
    to_event_id: int
    relationship_type: str
    confidence_label: ConfidenceLabel
    evidence_text: str
    evidence_source_ref: str | None
    created_by: str

class LoginRequest(BaseModel):
    email: str
    password: str


class AuthUserOut(ORMModel):
    id: int
    business_id: int
    email: str
    role: str
    is_active: bool


class PaymentOutcomeCreate(BaseModel):
    payment_id: int
    outcome: str = Field(min_length=1, max_length=100)
    notes: str | None = None
    occurred_at: datetime | None = None
    evidence_source_ref: str | None = None


class DisputeOutcomeCreate(BaseModel):
    dispute_id: int
    outcome: str = Field(min_length=1, max_length=100)
    notes: str | None = None
    occurred_at: datetime | None = None
    evidence_source_ref: str | None = None
    resolved_amount_paise: int | None = Field(default=None, ge=0)


class DeliveryOutcomeCreate(BaseModel):
    delivery_id: int
    outcome: str = Field(min_length=1, max_length=100)  # delivered/delayed/cancelled
    actual_date: date | None = None
    notes: str | None = None
    occurred_at: datetime | None = None
    evidence_source_ref: str | None = None


class AgentChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    history: list[dict[str, str]] = Field(default_factory=list, max_length=12)


class AgentEvidence(BaseModel):
    label: str
    entity_type: str | None = None
    entity_id: int | None = None
    reference: str | None = None
    amount_paise: int | None = None
    date: str | None = None
    confidence: str | None = None
    detail: str | None = None


class AgentChatResponse(BaseModel):
    ok: bool = True
    answer: str
    evidence: list[AgentEvidence] = Field(default_factory=list)
    tools_used: list[str] = Field(default_factory=list)
    memories_used: list[dict] = Field(default_factory=list)
    service_status: dict
    warnings: list[str] = Field(default_factory=list)
