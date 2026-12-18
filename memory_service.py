from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from config import Settings
from models import (
    Business,
    Customer,
    Delivery,
    Dispute,
    FinancialEvent,
    Invoice,
    MemorySyncRecord,
    Payment,
    Supplier,
    utcnow,
)
from repositories import (
    detect_repeated_supplier_charges,
    get_customer,
    get_supplier,
    invoice_outstanding_paise,
    invoice_paid_paise,
)

logger = logging.getLogger(__name__)


def bank_id_for_business(business_id: int) -> str:
    if not isinstance(business_id, int) or business_id <= 0:
        raise ValueError("Invalid business_id for memory bank")
    return f"wasool-business-{business_id}"


def _hash_content(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _money(paise: int | None) -> str:
    if paise is None:
        return "N/A"
    sign = "-" if paise < 0 else ""
    v = abs(int(paise))
    return f"{sign}₹{v // 100}.{v % 100:02d}"


def _dt(value: datetime | None) -> str:
    if not value:
        return "unknown time"
    return value.isoformat(sep=" ", timespec="seconds")


def _d(value) -> str:
    return value.isoformat() if value else "unknown date"


@dataclass
class SyncResult:
    processed: int = 0
    retained: int = 0
    skipped: int = 0
    failed: int = 0
    errors: list[dict[str, str]] = None  # type: ignore[assignment]

    def __post_init__(self):
        if self.errors is None:
            self.errors = []


class HindsightMemoryService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._client = None

    @property
    def configured(self) -> bool:
        return bool(self.settings.hindsight_api_key and self.settings.hindsight_base_url)

    def _get_client(self):
        if not self.configured:
            raise RuntimeError("Hindsight is not configured")
        if self._client is None:
            from hindsight_client import Hindsight

            self._client = Hindsight(
                base_url=self.settings.hindsight_base_url,
                api_key=self.settings.hindsight_api_key,
                timeout=20.0,
            )
        return self._client

    def close(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            try:
                import asyncio

                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    loop = None

                if loop and loop.is_running():
                    if hasattr(client, "aclose"):
                        task = loop.create_task(client.aclose())
                        task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
                    else:
                        client.close()
                else:
                    client.close()
            except Exception:
                # Best-effort cleanup only; never break request/teardown paths.
                pass

    async def aclose(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            try:
                if hasattr(client, "aclose"):
                    await client.aclose()
                else:
                    client.close()
            except Exception:
                pass

    def ensure_bank(self, *, business_id: int, business_name: str | None = None) -> str:
        bank_id = bank_id_for_business(business_id)
        client = self._get_client()
        name = (business_name or f"Wasool Business {business_id}")[:120]
        mission = (
            "Remember verified financial experiences for this business only. "
            "Preserve facts, dates, amounts, outcomes, and evidence. "
            "Do not invent missing facts and do not confuse possible dependencies with confirmed causation."
        )
        try:
            client.create_bank(
                bank_id=bank_id,
                name=name,
                mission=mission,
                retain_mission=(
                    "Extract factual financial memories: customer payment behavior, promises/outcomes, "
                    "supplier charges/discrepancies, disputes, delivery outcomes, and event relationships. "
                    "Keep amounts, dates, identifiers, and evidence."
                ),
            )
        except Exception as e:
            # Existing bank is fine; other errors should surface.
            msg = str(e).lower()
            if "already" in msg or "exists" in msg or "conflict" in msg or "409" in msg:
                return bank_id
            # Some SDKs raise API errors without clear text; try a lightweight read as existence check.
            try:
                client.get_bank_config(bank_id=bank_id)
                return bank_id
            except Exception:
                raise
        return bank_id

    def healthcheck(self, *, business_id: int, business_name: str | None = None) -> dict[str, Any]:
        if not self.configured:
            return {"configured": False, "available": False, "detail": "HINDSIGHT_API_KEY is not configured."}
        try:
            bank_id = self.ensure_bank(business_id=business_id, business_name=business_name)
            # lightweight call
            self._get_client().get_bank_config(bank_id=bank_id)
            return {"configured": True, "available": True, "bank_id": bank_id}
        except Exception as e:
            logger.warning("Hindsight healthcheck failed: %s", type(e).__name__)
            return {"configured": True, "available": False, "detail": "Hindsight service check failed."}

    def _format_memory_items(self, response: Any) -> list[dict[str, Any]]:
        items = []
        results = getattr(response, "results", None) or []
        for r in results:
            item = {
                "text": getattr(r, "text", None) or getattr(r, "content", None) or str(r),
                "document_id": getattr(r, "document_id", None),
                "type": getattr(r, "type", None),
                "date": getattr(r, "date", None) or getattr(r, "event_date", None) or getattr(r, "mentioned_at", None),
                "context": getattr(r, "context", None),
            }
            # normalize datetimes/objects
            for k, v in list(item.items()):
                if hasattr(v, "isoformat"):
                    item[k] = v.isoformat()
            # include metadata-like fields if present
            md = getattr(r, "metadata", None)
            if md:
                try:
                    item["metadata"] = dict(md)
                except Exception:
                    pass
            items.append(item)
        return items

    def recall(self, *, business_id: int, query: str, budget: str = "mid", max_tokens: int = 1024) -> dict[str, Any]:
        if not query or not query.strip():
            return {"available": True, "bank_id": bank_id_for_business(business_id), "results": []}
        bank_id = bank_id_for_business(business_id)
        client = self._get_client()
        # ensure bank exists (safe/no-duplicate) before recall
        try:
            client.get_bank_config(bank_id=bank_id)
        except Exception:
            # bank may not exist yet; that's not an auth failure for other businesses, it's just empty
            try:
                self.ensure_bank(business_id=business_id)
            except Exception:
                # if can't create (config/auth), propagate
                pass
        response = None
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                client = self._get_client()
                response = client.recall(
                    bank_id=bank_id,
                    query=query.strip()[:1000],
                    budget=budget,
                    max_tokens=max_tokens,
                )
                break
            except Exception as exc:
                last_exc = exc
                logger.warning("Hindsight recall attempt %d failed (%s); %s", attempt + 1, type(exc).__name__, "retrying with fresh client" if attempt == 0 else "giving up")
                self._client = None
        if response is None and last_exc is not None:
            raise last_exc
        return {
            "available": True,
            "bank_id": bank_id,
            "results": self._format_memory_items(response),
            "trace": getattr(response, "trace", None),
        }

    def retain_document(self, *, business_id: int, business_name: str | None, document_id: str, content: str, context: str, timestamp: datetime | None, metadata: dict[str, str]) -> None:
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                bank_id = self.ensure_bank(business_id=business_id, business_name=business_name)
                client = self._get_client()
                client.retain(
                    bank_id=bank_id,
                    content=content,
                    context=context[:256],
                    document_id=document_id,
                    timestamp=timestamp,
                    metadata={k: str(v)[:200] for k, v in metadata.items() if v is not None},
                )
                return
            except Exception as exc:
                last_exc = exc
                logger.warning("Hindsight retain attempt %d failed (%s)", attempt + 1, type(exc).__name__)
                self._client = None
        if last_exc is not None:
            raise last_exc

    def retain_user_note(self, *, business_id: int, business_name: str | None, note: str, entity_name: str | None = None) -> str:
        clean_note = (note or "").strip()
        if not clean_note:
            raise ValueError("Note content cannot be empty")
        ts = utcnow()
        doc_key = f"{business_id}:{clean_note}:{entity_name or ''}"
        doc_id = f"user_note:{hashlib.sha1(doc_key.encode('utf-8')).hexdigest()[:16]}"
        who = f" Regarding: {entity_name.strip()}." if entity_name and entity_name.strip() else ""
        content = (
            f"[USER NOTE] Business {business_name or f'Business {business_id}'} (ID {business_id}) "
            f"recorded on {_dt(ts)}.{who} Note: {clean_note}"
        )
        self.retain_document(
            business_id=business_id,
            business_name=business_name,
            document_id=doc_id,
            content=content,
            context="user_business_note",
            timestamp=ts,
            metadata={"source_type": "user_note", "entity": (entity_name or "")[:100]},
        )
        return doc_id

    def retain_chat_interaction(self, *, business_id: int, business_name: str | None, user_message: str, assistant_answer: str) -> str | None:
        if not self.configured:
            return None
        u = (user_message or "").strip()
        a = (assistant_answer or "").strip()
        if not u or not a:
            return None
        ts = utcnow()
        doc_id = f"chat:{hashlib.sha1(f'{business_id}:{ts.isoformat()}:{u}'.encode('utf-8')).hexdigest()[:16]}"
        content = (
            f"[CONVERSATION MEMORY] Business {business_name or f'Business {business_id}'} (ID {business_id}) "
            f"on {_dt(ts)}. User asked/shared: {u[:800]} | Wasool answered: {a[:1200]}"
        )
        self.retain_document(
            business_id=business_id,
            business_name=business_name,
            document_id=doc_id,
            content=content,
            context="agent_conversation",
            timestamp=ts,
            metadata={"source_type": "agent_conversation"},
        )
        return doc_id

    # ------------------------ content builders ------------------------

    def _invoice_content(self, db: Session, *, business: Business, inv: Invoice) -> dict[str, Any] | None:
        customer = db.get(Customer, inv.customer_id) if inv.customer_id else None
        supplier = db.get(Supplier, inv.supplier_id) if inv.supplier_id else None
        paid = invoice_paid_paise(db, business_id=business.id, invoice_id=inv.id)
        outstanding = invoice_outstanding_paise(db, business_id=business.id, invoice_id=inv.id)
        counterparty = customer.name if customer else (supplier.name if supplier else "Unknown counterparty")
        role = "customer" if inv.direction == "RECEIVABLE" else "supplier"
        facts = {
            "type": "invoice",
            "invoice_id": inv.id,
            "invoice_number": inv.invoice_number,
            "direction": inv.direction,
            "counterparty": counterparty,
            "counterparty_role": role,
            "issue_date": _d(inv.issue_date),
            "due_date": _d(inv.due_date),
            "total_paise": inv.total_paise,
            "paid_paise": paid,
            "outstanding_paise": outstanding,
            "status": inv.status,
        }
        lines = []
        for item in inv.items[:10]:
            lines.append(f"{item.description} (qty {item.quantity}, line {_money(item.line_total_paise)}, type {item.charge_type})")
        line_text = (" Line items: " + "; ".join(lines) + ".") if lines else ""
        content = (
            f"[FACT] Business {business.name} (ID {business.id}) {inv.direction.lower()} invoice {inv.invoice_number} (ID {inv.id}) "
            f"for {role} {counterparty}. Issued {_d(inv.issue_date)}, due {_d(inv.due_date)}. "
            f"Total {_money(inv.total_paise)}, paid {_money(paid)}, outstanding {_money(outstanding)}, status {inv.status}. "
            f"Source: invoice record.{line_text}"
        )
        return {"document_id": f"invoice:{inv.id}", "context": "financial_invoice", "timestamp": datetime.combine(inv.issue_date, datetime.min.time()), "content": content, "metadata": {"source_type": "invoice", "source_id": str(inv.id), "invoice_number": inv.invoice_number}, "hash_payload": facts}

    def _payment_content(self, db: Session, *, business: Business, p: Payment) -> dict[str, Any] | None:
        customer = db.get(Customer, p.customer_id) if p.customer_id else None
        supplier = db.get(Supplier, p.supplier_id) if p.supplier_id else None
        counterparty = customer.name if customer else (supplier.name if supplier else "Unknown counterparty")
        role = "customer" if p.direction == "RECEIVED" else "supplier"
        allocations = []
        for a in p.allocations[:10]:
            inv = db.get(Invoice, a.invoice_id)
            if inv:
                allocations.append(f"{inv.invoice_number} ({_money(a.amount_paise)})")
        alloc_text = (" Allocations: " + ", ".join(allocations) + ".") if allocations else " Allocations: none recorded."
        content = (
            f"[FACT] Business {business.name} recorded {p.direction.lower()} payment {p.id} "
            f"{'from' if p.direction == 'RECEIVED' else 'to'} {role} {counterparty} on {_d(p.payment_date)} "
            f"for {_money(p.amount_paise)} (method {p.method}, status {p.status}, reference {p.reference or 'none'})."
            f"{alloc_text} Source: payment record."
        )
        facts = {"type": "payment", "payment_id": p.id, "direction": p.direction, "counterparty": counterparty, "date": _d(p.payment_date), "amount_paise": p.amount_paise, "status": p.status, "allocations": allocations}
        return {"document_id": f"payment:{p.id}", "context": "financial_payment", "timestamp": datetime.combine(p.payment_date, datetime.min.time()), "content": content, "metadata": {"source_type": "payment", "source_id": str(p.id)}, "hash_payload": facts}

    def _dispute_content(self, db: Session, *, business: Business, d: Dispute) -> dict[str, Any] | None:
        customer = db.get(Customer, d.customer_id) if d.customer_id else None
        supplier = db.get(Supplier, d.supplier_id) if d.supplier_id else None
        counterparty = customer.name if customer else (supplier.name if supplier else "Unknown counterparty")
        inv = db.get(Invoice, d.invoice_id)
        inv_ref = f"{inv.invoice_number} (ID {inv.id})" if inv else f"invoice ID {d.invoice_id}"
        content = (
            f"[FACT] Business {business.name} dispute {d.id} for {counterparty} on {inv_ref}. "
            f"Reason: {d.reason}. Disputed amount {_money(d.disputed_amount_paise)}. Status {d.status}. "
            f"Opened {_dt(d.opened_at)}" + (f", resolved {_dt(d.resolved_at)}" if d.resolved_at else "") + ". "
            + (f"Resolution note: {d.resolution_note}. " if d.resolution_note else "")
            + "Source: dispute record."
        )
        facts = {"type": "dispute", "dispute_id": d.id, "invoice_id": d.invoice_id, "counterparty": counterparty, "reason": d.reason, "amount_paise": d.disputed_amount_paise, "status": d.status, "resolved_at": _dt(d.resolved_at), "resolution_note": d.resolution_note}
        return {"document_id": f"dispute:{d.id}", "context": "financial_dispute", "timestamp": d.opened_at, "content": content, "metadata": {"source_type": "dispute", "source_id": str(d.id)}, "hash_payload": facts}

    def _delivery_content(self, db: Session, *, business: Business, d: Delivery) -> dict[str, Any] | None:
        supplier = db.get(Supplier, d.supplier_id)
        inv = db.get(Invoice, d.related_invoice_id) if d.related_invoice_id else None
        content = (
            f"[FACT] Business {business.name} delivery {d.id} for supplier {supplier.name if supplier else d.supplier_id}. "
            f"Status {d.status}. Promised {_d(d.promised_date)}, actual {_d(d.actual_date)}. "
            + (f"Related invoice {inv.invoice_number}. " if inv else "")
            + (f"Notes: {d.notes}. " if d.notes else "")
            + "Source: delivery record."
        )
        ts = datetime.combine(d.actual_date or d.promised_date or utcnow().date(), datetime.min.time())
        facts = {"type": "delivery", "delivery_id": d.id, "supplier": supplier.name if supplier else d.supplier_id, "status": d.status, "promised": _d(d.promised_date), "actual": _d(d.actual_date), "notes": d.notes}
        return {"document_id": f"delivery:{d.id}", "context": "supplier_delivery", "timestamp": ts, "content": content, "metadata": {"source_type": "delivery", "source_id": str(d.id)}, "hash_payload": facts}

    def _event_content(self, db: Session, *, business: Business, e: FinancialEvent) -> dict[str, Any] | None:
        # Avoid duplicating low-level invoice/payment rows except meaningful ones
        meaningful_types = {
            "CUSTOMER_PAYMENT_DELAYED", "SUPPLIER_PAYMENT_DUE", "CASH_SHORTAGE_RISK",
            "SUPPLIER_CHARGE_DISCREPANCY", "PAYMENT_OUTCOME_RECORDED", "DISPUTE_OUTCOME_RECORDED",
            "DELIVERY_OUTCOME_RECORDED", "PAYMENT_PROMISE_MISSED", "SUPPLIER_PAYMENT_DELAYED",
        }
        if e.event_type not in meaningful_types and not e.event_type.endswith("_DELAYED") and "DISCREPANCY" not in e.event_type and "OUTCOME" not in e.event_type:
            return None
        customer = db.get(Customer, e.customer_id) if e.customer_id else None
        supplier = db.get(Supplier, e.supplier_id) if e.supplier_id else None
        who = f" Customer: {customer.name}." if customer else ""
        who += f" Supplier: {supplier.name}." if supplier else ""
        amt = f" Amount {_money(e.amount_paise)}." if e.amount_paise is not None else ""
        content = (
            f"[FACT] Business {business.name} financial event {e.id} ({e.event_type}) at {_dt(e.occurred_at)}. "
            f"Title: {e.title}. "
            + (f"Details: {e.description}. " if e.description else "")
            + f"Verification: {e.verification_status}.{who}{amt} Source: financial event record."
        )
        facts = {"type": "event", "event_id": e.id, "event_type": e.event_type, "title": e.title, "description": e.description, "amount_paise": e.amount_paise, "occurred_at": _dt(e.occurred_at), "customer": customer.name if customer else None, "supplier": supplier.name if supplier else None}
        return {"document_id": f"event:{e.id}", "context": "financial_event", "timestamp": e.occurred_at, "content": content, "metadata": {"source_type": "event", "source_id": str(e.id), "event_type": e.event_type}, "hash_payload": facts}

    def _repeated_charge_contents(self, db: Session, *, business: Business) -> list[dict[str, Any]]:
        out = []
        suppliers = db.scalars(select(Supplier).where(Supplier.business_id == business.id)).all()
        for s in suppliers:
            findings = detect_repeated_supplier_charges(db, business_id=business.id, supplier_id=s.id)
            for f in findings:
                fid = f"{s.id}:{f['description']}:{f['amount_paise']}:{f['charge_type']}"
                content = (
                    f"[OBSERVED PATTERN] Business {business.name} repeated supplier charge pattern for {s.name} (supplier ID {s.id}). "
                    f"Description '{f['description']}' ({f['charge_type']}) amount {_money(f['amount_paise'])} occurred {f['occurrences']} times "
                    f"between {_d(f['first_seen'])} and {_d(f['last_seen'])}. "
                    f"Evidence: {f['evidence']} "
                    "This is a pattern needing review; it is not proof of fraud by itself. Source: deterministic charge analysis."
                )
                facts = {"type": "repeated_charge", "supplier_id": s.id, "supplier": s.name, **f}
                ts = datetime.combine(f['last_seen'], datetime.min.time()) if f.get('last_seen') else utcnow()
                out.append({"document_id": f"repeated_charge:{hashlib.sha1(fid.encode()).hexdigest()[:16]}", "context": "supplier_repeated_charge", "timestamp": ts, "content": content, "metadata": {"source_type": "repeated_charge", "source_id": fid}, "hash_payload": facts})
        return out

    # ------------------------ sync ------------------------

    def _collect_docs(self, db: Session, *, business_id: int) -> list[dict[str, Any]]:
        business = db.get(Business, business_id)
        if not business:
            raise LookupError("Business not found")
        docs: list[dict[str, Any]] = []

        for inv in db.scalars(select(Invoice).where(Invoice.business_id == business_id)).all():
            item = self._invoice_content(db, business=business, inv=inv)
            if item: docs.append(item)
        for p in db.scalars(select(Payment).where(Payment.business_id == business_id)).all():
            item = self._payment_content(db, business=business, p=p)
            if item: docs.append(item)
        for d in db.scalars(select(Dispute).where(Dispute.business_id == business_id)).all():
            item = self._dispute_content(db, business=business, d=d)
            if item: docs.append(item)
        for d in db.scalars(select(Delivery).where(Delivery.business_id == business_id)).all():
            item = self._delivery_content(db, business=business, d=d)
            if item: docs.append(item)
        for e in db.scalars(select(FinancialEvent).where(FinancialEvent.business_id == business_id)).all():
            item = self._event_content(db, business=business, e=e)
            if item: docs.append(item)
        docs.extend(self._repeated_charge_contents(db, business=business))

        # stable ordering
        docs.sort(key=lambda x: x["document_id"])
        return docs

    def sync_business(self, db: Session, *, business_id: int, force: bool = False) -> dict[str, Any]:
        if not self.configured:
            return {"configured": False, "available": False, "processed": 0, "retained": 0, "skipped": 0, "failed": 0, "errors": [{"error": "HINDSIGHT_API_KEY is not configured"}]}

        business = db.get(Business, business_id)
        if not business:
            raise LookupError("Business not found")

        # Fail early / clearly on config/auth/connectivity by ensuring bank.
        try:
            bank_id = self.ensure_bank(business_id=business_id, business_name=business.name)
        except Exception as e:
            logger.warning("Hindsight bank unavailable for business %s: %s", business_id, type(e).__name__)
            return {
                "configured": True,
                "available": False,
                "bank_id": bank_id_for_business(business_id),
                "processed": 0,
                "retained": 0,
                "skipped": 0,
                "failed": 0,
                "errors": [{"error": "hindsight_unavailable"}],
            }
        docs = self._collect_docs(db, business_id=business_id)
        result = SyncResult()

        for doc in docs:
            result.processed += 1
            source_type = doc["metadata"]["source_type"]
            source_id = str(doc["metadata"]["source_id"])
            content_hash = _hash_content(doc["hash_payload"])
            existing = db.scalar(
                select(MemorySyncRecord).where(
                    MemorySyncRecord.business_id == business_id,
                    MemorySyncRecord.source_type == source_type,
                    MemorySyncRecord.source_id == source_id,
                )
            )
            if existing and existing.status == "synced" and existing.content_hash == content_hash and not force:
                result.skipped += 1
                continue

            record = existing or MemorySyncRecord(
                business_id=business_id,
                source_type=source_type,
                source_id=source_id,
                content_hash=content_hash,
                hindsight_document_id=doc["document_id"],
                status="pending",
            )
            record.content_hash = content_hash
            record.hindsight_document_id = doc["document_id"]
            record.status = "pending"
            record.last_error = None
            record.synced_at = None
            db.add(record)
            db.flush()

            try:
                self.retain_document(
                    business_id=business_id,
                    business_name=business.name,
                    document_id=doc["document_id"],
                    content=doc["content"],
                    context=doc["context"],
                    timestamp=doc.get("timestamp"),
                    metadata=doc["metadata"],
                )
                record.status = "synced"
                record.synced_at = utcnow()
                record.last_error = None
                db.flush()
                result.retained += 1
            except Exception as e:
                logger.warning("Hindsight retain failed for %s:%s (%s)", source_type, source_id, type(e).__name__)
                record.status = "failed"
                record.last_error = f"{type(e).__name__}: retain failed"
                db.flush()
                result.failed += 1
                result.errors.append({"source_type": source_type, "source_id": source_id, "error": "retain_failed"})

        return {
            "configured": True,
            "available": result.failed == 0,
            "bank_id": bank_id,
            "processed": result.processed,
            "retained": result.retained,
            "skipped": result.skipped,
            "failed": result.failed,
            "errors": result.errors[:20],
        }

    def status(self, db: Session, *, business_id: int) -> dict[str, Any]:
        rows = db.scalars(select(MemorySyncRecord).where(MemorySyncRecord.business_id == business_id)).all()
        by_status: dict[str, int] = {}
        for r in rows:
            by_status[r.status] = by_status.get(r.status, 0) + 1
        last_synced = max((r.synced_at for r in rows if r.synced_at), default=None)
        return {
            "configured": self.configured,
            "bank_id": bank_id_for_business(business_id),
            "total_records": len(rows),
            "by_status": by_status,
            "last_synced_at": last_synced.isoformat() if last_synced else None,
        }
