from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from models import (
    Customer,
    Delivery,
    Dispute,
    FinancialEvent,
    IngestionBatch,
    Invoice,
    Payment,
    Supplier,
    utcnow,
)
from repositories import (
    TenantAccessError,
    create_customer,
    create_financial_event,
    create_invoice,
    create_payment,
    create_supplier,
    get_customer,
    get_supplier,
    record_audit_event,
)

logger = logging.getLogger(__name__)

MAX_IMPORT_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_IMPORT_RECORDS = 2000
SUPPORTED_CURRENCIES = {"INR"}
SUPPORTED_RECORD_TYPES = {
    "customer",
    "supplier",
    "invoice",
    "payment",
    "delivery",
    "dispute",
    "event",
}

_RECORD_TYPE_ALIASES = {
    "customers": "customer",
    "suppliers": "supplier",
    "invoices": "invoice",
    "payments": "payment",
    "deliveries": "delivery",
    "disputes": "dispute",
    "events": "event",
    "financial_event": "event",
    "financial_events": "event",
}

_PROCESSING_ORDER = {
    "customer": 0,
    "supplier": 1,
    "invoice": 2,
    "payment": 3,
    "delivery": 4,
    "dispute": 5,
    "event": 6,
}


class ImportParseError(ValueError):
    pass


@dataclass
class ParsedRecord:
    row_index: int
    record_type: str
    raw: dict[str, Any]


@dataclass
class NormalizedRecord:
    row_index: int
    record_type: str
    source_ref: str
    fingerprint: str
    data: dict[str, Any]


@dataclass
class ImportReport:
    batch_id: int | None = None
    status: str = "completed"
    source_name: str = ""
    source_type: str = ""
    total_received: int = 0
    inserted: int = 0
    skipped_duplicates: int = 0
    rejected: int = 0
    conflicts: int = 0
    errors: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    memory_sync: dict[str, Any] | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "status": self.status,
            "source_name": self.source_name,
            "source_type": self.source_type,
            "total_received": self.total_received,
            "inserted": self.inserted,
            "skipped_duplicates": self.skipped_duplicates,
            "rejected": self.rejected,
            "conflicts": self.conflicts,
            "requires_attention": self.rejected + self.conflicts,
            "errors": self.errors[:100],
            "warnings": self.warnings,
            "memory_sync": self.memory_sync,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
        }


def _clean_str(val: Any) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    return s if s else None


def _norm_type(val: Any) -> str | None:
    s = _clean_str(val)
    if not s:
        return None
    low = s.lower()
    return _RECORD_TYPE_ALIASES.get(low, low)


def _parse_iso_date(val: Any, field_name: str) -> date:
    s = _clean_str(val)
    if not s:
        raise ValueError(f"Missing required date field '{field_name}'")
    # Accept strict YYYY-MM-DD or ISO datetime prefix; reject ambiguous slash formats.
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        date_part = s[:10]
        try:
            return date.fromisoformat(date_part)
        except ValueError as exc:
            raise ValueError(f"Invalid date for '{field_name}': {s}") from exc
    raise ValueError(f"Invalid or ambiguous date format for '{field_name}' (expected YYYY-MM-DD): {s}")


def _parse_iso_datetime(val: Any, field_name: str) -> datetime:
    s = _clean_str(val)
    if not s:
        raise ValueError(f"Missing required datetime field '{field_name}'")
    try:
        if len(s) == 10 and s[4] == "-" and s[7] == "-":
            return datetime.combine(date.fromisoformat(s), datetime.min.time())
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.replace(tzinfo=None) if dt.tzinfo else dt
    except ValueError as exc:
        raise ValueError(f"Invalid datetime for '{field_name}': {s}") from exc


def _parse_paise(
    raw: dict[str, Any],
    *,
    paise_key: str,
    decimal_key: str,
    field_label: str,
    required: bool = True,
    allow_zero: bool = False,
) -> int | None:
    p_val = raw.get(paise_key)
    d_val = raw.get(decimal_key)
    if _clean_str(p_val) is not None:
        try:
            dec = Decimal(str(p_val).strip())
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(f"Invalid integer paise for '{field_label}': {p_val}") from exc
        if not dec.is_finite() or dec != int(dec):
            raise ValueError(f"'{paise_key}' must be a whole integer number of paise: {p_val}")
        amount = int(dec)
    elif _clean_str(d_val) is not None:
        s = str(d_val).strip().replace(",", "")
        try:
            dec = Decimal(s)
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(f"Invalid monetary amount for '{field_label}': {d_val}") from exc
        if not dec.is_finite():
            raise ValueError(f"Invalid monetary amount for '{field_label}': {d_val}")
        scaled = dec * Decimal(100)
        if scaled != int(scaled):
            raise ValueError(f"'{decimal_key}' has more than 2 decimal places: {d_val}")
        amount = int(scaled)
    else:
        if required:
            raise ValueError(f"Missing required monetary amount '{paise_key}' or '{decimal_key}'")
        return None

    if allow_zero:
        if amount < 0:
            raise ValueError(f"'{field_label}' cannot be negative")
    else:
        if amount <= 0:
            raise ValueError(f"'{field_label}' must be greater than zero")
    return amount


def _validate_currency(raw: dict[str, Any]) -> str:
    cur = _clean_str(raw.get("currency"))
    if not cur:
        raise ValueError("Missing required currency (must be explicitly specified, e.g. INR)")
    upper = cur.upper()
    if upper not in SUPPORTED_CURRENCIES:
        raise ValueError(f"Unsupported currency '{cur}'. Supported currencies: {', '.join(sorted(SUPPORTED_CURRENCIES))}")
    return upper


def _stable_fingerprint(record_type: str, canonical: dict[str, Any]) -> str:
    payload = json.dumps({"record_type": record_type, **canonical}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _detect_source_type(filename: str | None, content_type: str | None, explicit_type: str | None) -> str:
    if explicit_type:
        t = explicit_type.strip().lower()
        if t in {"csv", "json"}:
            return t
        raise ImportParseError(f"Unsupported import format '{explicit_type}'. Only CSV and JSON are supported.")
    if filename:
        low = filename.strip().lower()
        if low.endswith(".csv"):
            return "csv"
        if low.endswith(".json"):
            return "json"
        raise ImportParseError("Unsupported file extension. Only .csv and .json files are allowed.")
    if content_type and "json" in content_type.lower():
        return "json"
    if content_type and "csv" in content_type.lower():
        return "csv"
    raise ImportParseError("Could not determine import format. Upload a .csv or .json file.")


def parse_import_bytes(
    content: bytes,
    *,
    filename: str | None = None,
    content_type: str | None = None,
    source_type: str | None = None,
    default_record_type: str | None = None,
) -> tuple[str, list[ParsedRecord]]:
    if not content:
        raise ImportParseError("Uploaded dataset is empty.")
    if len(content) > MAX_IMPORT_BYTES:
        raise ImportParseError(f"Dataset exceeds maximum allowed size of {MAX_IMPORT_BYTES // (1024 * 1024)} MB.")

    fmt = _detect_source_type(filename, content_type, source_type)
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ImportParseError("File must be valid UTF-8 text.") from exc

    if not text.strip():
        raise ImportParseError("Uploaded dataset contains no records.")

    default_rt = _norm_type(default_record_type) if default_record_type else None
    if default_rt and default_rt not in SUPPORTED_RECORD_TYPES:
        raise ImportParseError(f"Unsupported default_record_type '{default_record_type}'.")

    records: list[ParsedRecord] = []
    if fmt == "json":
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ImportParseError(f"Malformed JSON: {exc.msg} (line {exc.lineno}, col {exc.colno})") from exc

        if isinstance(parsed, list):
            for idx, item in enumerate(parsed, start=1):
                if not isinstance(item, dict):
                    raise ImportParseError(f"JSON item at index {idx - 1} must be an object.")
                rt = _norm_type(item.get("record_type") or item.get("type")) or default_rt or "unknown"
                records.append(ParsedRecord(row_index=idx, record_type=rt, raw=item))
        elif isinstance(parsed, dict):
            top_rt = _norm_type(parsed.get("record_type") or parsed.get("dataset_type")) or default_rt
            if "records" in parsed:
                if not isinstance(parsed["records"], list):
                    raise ImportParseError("JSON 'records' field must be an array.")
                for idx, item in enumerate(parsed["records"], start=1):
                    if not isinstance(item, dict):
                        raise ImportParseError(f"JSON record at index {idx - 1} must be an object.")
                    rt = _norm_type(item.get("record_type") or item.get("type")) or top_rt or "unknown"
                    records.append(ParsedRecord(row_index=idx, record_type=rt, raw=item))
            else:
                # Typed bucket format: {"customers": [...], "invoices": [...], ...}
                row_counter = 0
                found_bucket = False
                for key, rtype in _RECORD_TYPE_ALIASES.items():
                    if key in parsed:
                        found_bucket = True
                        bucket = parsed[key]
                        if not isinstance(bucket, list):
                            raise ImportParseError(f"JSON field '{key}' must be an array.")
                        for item in bucket:
                            row_counter += 1
                            if not isinstance(item, dict):
                                raise ImportParseError(f"Item in '{key}' must be an object.")
                            records.append(ParsedRecord(row_index=row_counter, record_type=rtype, raw=item))
                if not found_bucket:
                    raise ImportParseError(
                        "JSON object must contain a 'records' array or typed arrays (e.g. 'customers', 'invoices', 'payments')."
                    )
        else:
            raise ImportParseError("JSON root must be an array of records or an object.")
    else:
        # CSV
        try:
            reader = csv.DictReader(io.StringIO(text))
            if not reader.fieldnames or all(not (f or "").strip() for f in reader.fieldnames):
                raise ImportParseError("Malformed CSV: missing header row.")
            clean_fields = [f.strip() if f else "" for f in reader.fieldnames]
            reader.fieldnames = clean_fields
            for idx, row in enumerate(reader, start=1):
                if None in row:
                    raise ImportParseError(f"Malformed CSV at row {idx}: more columns than headers.")
                cleaned_row = {k: v for k, v in row.items() if k}
                if all(_clean_str(v) is None for v in cleaned_row.values()):
                    continue
                rt = _norm_type(cleaned_row.get("record_type") or cleaned_row.get("type")) or default_rt or "unknown"
                records.append(ParsedRecord(row_index=idx, record_type=rt, raw=cleaned_row))
        except csv.Error as exc:
            raise ImportParseError(f"Malformed CSV: {exc}") from exc

    if not records:
        raise ImportParseError("Dataset contains no non-empty records.")
    if len(records) > MAX_IMPORT_RECORDS:
        raise ImportParseError(f"Dataset exceeds maximum limit of {MAX_IMPORT_RECORDS} records per import.")

    return fmt, records


def _normalize_record(rec: ParsedRecord) -> NormalizedRecord:
    rt = rec.record_type
    if rt not in SUPPORTED_RECORD_TYPES:
        raise ValueError(f"Unsupported or missing record_type '{rt}'. Supported: {', '.join(sorted(SUPPORTED_RECORD_TYPES))}")

    raw = rec.raw
    explicit_ref = _clean_str(raw.get("source_ref"))
    if explicit_ref and len(explicit_ref) > 100:
        raise ValueError("source_ref exceeds maximum length of 100 characters")

    if rt == "customer":
        name = _clean_str(raw.get("name"))
        if not name:
            raise ValueError("Customer 'name' is required")
        ext = _clean_str(raw.get("external_ref"))
        email = _clean_str(raw.get("email"))
        phone = _clean_str(raw.get("phone"))
        canonical = {"name": name.lower(), "external_ref": ext, "email": email, "phone": phone}
        fp = _stable_fingerprint(rt, canonical)
        return NormalizedRecord(
            row_index=rec.row_index,
            record_type=rt,
            source_ref=explicit_ref or f"import:{fp[:24]}",
            fingerprint=fp,
            data={"name": name, "external_ref": ext, "email": email, "phone": phone},
        )

    if rt == "supplier":
        name = _clean_str(raw.get("name"))
        if not name:
            raise ValueError("Supplier 'name' is required")
        ext = _clean_str(raw.get("external_ref"))
        email = _clean_str(raw.get("email"))
        phone = _clean_str(raw.get("phone"))
        canonical = {"name": name.lower(), "external_ref": ext, "email": email, "phone": phone}
        fp = _stable_fingerprint(rt, canonical)
        return NormalizedRecord(
            row_index=rec.row_index,
            record_type=rt,
            source_ref=explicit_ref or f"import:{fp[:24]}",
            fingerprint=fp,
            data={"name": name, "external_ref": ext, "email": email, "phone": phone},
        )

    if rt == "invoice":
        direction = (_clean_str(raw.get("direction")) or "").upper()
        if direction not in {"RECEIVABLE", "PAYABLE"}:
            raise ValueError("Invoice 'direction' must be RECEIVABLE or PAYABLE")
        invoice_number = _clean_str(raw.get("invoice_number"))
        if not invoice_number:
            raise ValueError("Invoice 'invoice_number' is required")
        issue_date = _parse_iso_date(raw.get("issue_date"), "issue_date")
        due_date = _parse_iso_date(raw.get("due_date"), "due_date")
        if due_date < issue_date:
            raise ValueError("Invoice 'due_date' cannot be earlier than 'issue_date'")
        currency = _validate_currency(raw)
        total_paise = _parse_paise(raw, paise_key="total_paise", decimal_key="total_amount", field_label="total_paise", allow_zero=True)
        if total_paise is None:
            total_paise = _parse_paise(raw, paise_key="total_paise", decimal_key="amount", field_label="total_paise", allow_zero=True)
        subtotal_paise = _parse_paise(raw, paise_key="subtotal_paise", decimal_key="subtotal_amount", field_label="subtotal_paise", required=False, allow_zero=True)
        tax_paise = _parse_paise(raw, paise_key="tax_paise", decimal_key="tax_amount", field_label="tax_paise", required=False, allow_zero=True)
        if subtotal_paise is None and tax_paise is None:
            subtotal_paise = total_paise
            tax_paise = 0
        else:
            subtotal_paise = subtotal_paise if subtotal_paise is not None else 0
            tax_paise = tax_paise if tax_paise is not None else 0
            if subtotal_paise + tax_paise != total_paise:
                raise ValueError(f"Invoice subtotal ({subtotal_paise}) + tax ({tax_paise}) does not equal total ({total_paise})")

        if direction == "RECEIVABLE":
            party_ref = _clean_str(raw.get("customer_ref") or raw.get("customer_external_ref"))
            party_name = _clean_str(raw.get("customer_name"))
            party_id = raw.get("customer_id")
            if not (party_ref or party_name or party_id):
                raise ValueError("RECEIVABLE invoice requires customer_ref, customer_name, or customer_id")
        else:
            party_ref = _clean_str(raw.get("supplier_ref") or raw.get("supplier_external_ref"))
            party_name = _clean_str(raw.get("supplier_name"))
            party_id = raw.get("supplier_id")
            if not (party_ref or party_name or party_id):
                raise ValueError("PAYABLE invoice requires supplier_ref, supplier_name, or supplier_id")

        items_raw = raw.get("items")
        items: list[dict[str, Any]] = []
        if isinstance(items_raw, list):
            for it in items_raw:
                if not isinstance(it, dict):
                    raise ValueError("Each invoice item must be an object")
                desc = _clean_str(it.get("description"))
                if not desc:
                    raise ValueError("Invoice item 'description' is required")
                qty = int(it.get("quantity", 1))
                if qty <= 0:
                    raise ValueError("Invoice item 'quantity' must be > 0")
                actual_p = _parse_paise(it, paise_key="actual_unit_price_paise", decimal_key="actual_unit_price", field_label="actual_unit_price_paise", allow_zero=True)
                line_p = _parse_paise(it, paise_key="line_total_paise", decimal_key="line_total", field_label="line_total_paise", required=False, allow_zero=True)
                if line_p is None:
                    line_p = actual_p * qty
                exp_p = _parse_paise(it, paise_key="expected_unit_price_paise", decimal_key="expected_unit_price", field_label="expected_unit_price_paise", required=False, allow_zero=True)
                items.append({
                    "description": desc,
                    "quantity": qty,
                    "expected_unit_price_paise": exp_p,
                    "actual_unit_price_paise": actual_p,
                    "line_total_paise": line_p,
                    "charge_type": (_clean_str(it.get("charge_type")) or "NORMAL").upper(),
                    "is_discrepancy_flag": bool(it.get("is_discrepancy_flag", False)),
                    "source_ref": _clean_str(it.get("source_ref")),
                })
        elif _clean_str(raw.get("item_description")):
            desc = _clean_str(raw.get("item_description"))
            ct = (_clean_str(raw.get("charge_type")) or "NORMAL").upper()
            items.append({
                "description": desc,
                "quantity": 1,
                "expected_unit_price_paise": total_paise if ct == "NORMAL" else None,
                "actual_unit_price_paise": total_paise,
                "line_total_paise": total_paise,
                "charge_type": ct,
                "is_discrepancy_flag": ct != "NORMAL",
                "source_ref": None,
            })

        status_val = (_clean_str(raw.get("status")) or "open").lower()
        notes = _clean_str(raw.get("notes"))
        canonical = {
            "direction": direction,
            "invoice_number": invoice_number,
            "issue_date": issue_date.isoformat(),
            "due_date": due_date.isoformat(),
            "currency": currency,
            "total_paise": total_paise,
            "party": party_ref or party_name or str(party_id),
        }
        fp = _stable_fingerprint(rt, canonical)
        return NormalizedRecord(
            row_index=rec.row_index,
            record_type=rt,
            source_ref=explicit_ref or f"import:{fp[:24]}",
            fingerprint=fp,
            data={
                "direction": direction,
                "invoice_number": invoice_number,
                "issue_date": issue_date,
                "due_date": due_date,
                "currency": currency,
                "subtotal_paise": subtotal_paise,
                "tax_paise": tax_paise,
                "total_paise": total_paise,
                "status": status_val,
                "notes": notes,
                "party_ref": party_ref,
                "party_name": party_name,
                "party_id": int(party_id) if _clean_str(party_id) is not None else None,
                "items": items,
            },
        )

    if rt == "payment":
        direction = (_clean_str(raw.get("direction")) or "").upper()
        if direction not in {"RECEIVED", "PAID"}:
            raise ValueError("Payment 'direction' must be RECEIVED or PAID")
        payment_date = _parse_iso_date(raw.get("payment_date"), "payment_date")
        currency = _validate_currency(raw)
        amount_paise = _parse_paise(raw, paise_key="amount_paise", decimal_key="amount", field_label="amount_paise", allow_zero=False)
        if direction == "RECEIVED":
            party_ref = _clean_str(raw.get("customer_ref") or raw.get("customer_external_ref"))
            party_name = _clean_str(raw.get("customer_name"))
            party_id = raw.get("customer_id")
            if not (party_ref or party_name or party_id):
                raise ValueError("RECEIVED payment requires customer_ref, customer_name, or customer_id")
        else:
            party_ref = _clean_str(raw.get("supplier_ref") or raw.get("supplier_external_ref"))
            party_name = _clean_str(raw.get("supplier_name"))
            party_id = raw.get("supplier_id")
            if not (party_ref or party_name or party_id):
                raise ValueError("PAID payment requires supplier_ref, supplier_name, or supplier_id")

        method = (_clean_str(raw.get("method")) or "bank_transfer").lower()
        reference = _clean_str(raw.get("reference"))
        status_val = (_clean_str(raw.get("status")) or "completed").lower()
        notes = _clean_str(raw.get("notes"))
        invoice_number = _clean_str(raw.get("invoice_number"))
        allocated_paise = _parse_paise(raw, paise_key="allocated_paise", decimal_key="allocated_amount", field_label="allocated_paise", required=False, allow_zero=False)
        if allocated_paise is not None and allocated_paise > amount_paise:
            raise ValueError("Allocated amount cannot exceed payment amount")

        canonical = {
            "direction": direction,
            "payment_date": payment_date.isoformat(),
            "currency": currency,
            "amount_paise": amount_paise,
            "reference": reference,
            "party": party_ref or party_name or str(party_id),
            "invoice_number": invoice_number,
        }
        fp = _stable_fingerprint(rt, canonical)
        return NormalizedRecord(
            row_index=rec.row_index,
            record_type=rt,
            source_ref=explicit_ref or f"import:{fp[:24]}",
            fingerprint=fp,
            data={
                "direction": direction,
                "payment_date": payment_date,
                "currency": currency,
                "amount_paise": amount_paise,
                "method": method,
                "reference": reference,
                "status": status_val,
                "notes": notes,
                "party_ref": party_ref,
                "party_name": party_name,
                "party_id": int(party_id) if _clean_str(party_id) is not None else None,
                "invoice_number": invoice_number,
                "allocated_paise": allocated_paise,
            },
        )

    if rt == "delivery":
        party_ref = _clean_str(raw.get("supplier_ref") or raw.get("supplier_external_ref"))
        party_name = _clean_str(raw.get("supplier_name"))
        party_id = raw.get("supplier_id")
        if not (party_ref or party_name or party_id):
            raise ValueError("Delivery requires supplier_ref, supplier_name, or supplier_id")
        promised_date = _parse_iso_date(raw.get("promised_date"), "promised_date") if _clean_str(raw.get("promised_date")) else None
        actual_date = _parse_iso_date(raw.get("actual_date"), "actual_date") if _clean_str(raw.get("actual_date")) else None
        status_val = (_clean_str(raw.get("status")) or "pending").lower()
        if status_val not in {"pending", "delivered", "delayed", "cancelled"}:
            raise ValueError(f"Invalid delivery status '{status_val}'")
        invoice_number = _clean_str(raw.get("invoice_number"))
        notes = _clean_str(raw.get("notes"))
        canonical = {
            "party": party_ref or party_name or str(party_id),
            "promised_date": promised_date.isoformat() if promised_date else None,
            "actual_date": actual_date.isoformat() if actual_date else None,
            "status": status_val,
            "invoice_number": invoice_number,
            "notes": notes,
        }
        fp = _stable_fingerprint(rt, canonical)
        return NormalizedRecord(
            row_index=rec.row_index,
            record_type=rt,
            source_ref=explicit_ref or f"import:{fp[:24]}",
            fingerprint=fp,
            data={
                "party_ref": party_ref,
                "party_name": party_name,
                "party_id": int(party_id) if _clean_str(party_id) is not None else None,
                "promised_date": promised_date,
                "actual_date": actual_date,
                "status": status_val,
                "invoice_number": invoice_number,
                "notes": notes,
            },
        )

    if rt == "dispute":
        invoice_number = _clean_str(raw.get("invoice_number"))
        if not invoice_number:
            raise ValueError("Dispute 'invoice_number' is required")
        reason = _clean_str(raw.get("reason"))
        if not reason:
            raise ValueError("Dispute 'reason' is required")
        disputed_paise = _parse_paise(raw, paise_key="disputed_amount_paise", decimal_key="disputed_amount", field_label="disputed_amount_paise", allow_zero=True)
        status_val = (_clean_str(raw.get("status")) or "OPEN").upper()
        opened_at = _parse_iso_datetime(raw.get("opened_at"), "opened_at") if _clean_str(raw.get("opened_at")) else utcnow()
        canonical = {
            "invoice_number": invoice_number,
            "reason": reason,
            "disputed_amount_paise": disputed_paise,
            "status": status_val,
        }
        fp = _stable_fingerprint(rt, canonical)
        return NormalizedRecord(
            row_index=rec.row_index,
            record_type=rt,
            source_ref=explicit_ref or f"import:{fp[:24]}",
            fingerprint=fp,
            data={
                "invoice_number": invoice_number,
                "reason": reason,
                "disputed_amount_paise": disputed_paise,
                "status": status_val,
                "opened_at": opened_at,
                "resolution_note": _clean_str(raw.get("resolution_note")),
            },
        )

    # event
    event_type = (_clean_str(raw.get("event_type")) or "").upper()
    if not event_type:
        raise ValueError("Event 'event_type' is required")
    title = _clean_str(raw.get("title"))
    if not title:
        raise ValueError("Event 'title' is required")
    occurred_at = _parse_iso_datetime(raw.get("occurred_at"), "occurred_at")
    amount_paise = _parse_paise(raw, paise_key="amount_paise", decimal_key="amount", field_label="amount_paise", required=False, allow_zero=True)
    description = _clean_str(raw.get("description"))
    canonical = {
        "event_type": event_type,
        "title": title,
        "occurred_at": occurred_at.isoformat(),
        "amount_paise": amount_paise,
    }
    fp = _stable_fingerprint(rt, canonical)
    return NormalizedRecord(
        row_index=rec.row_index,
        record_type=rt,
        source_ref=explicit_ref or f"import:{fp[:24]}",
        fingerprint=fp,
        data={
            "event_type": event_type,
            "title": title,
            "description": description,
            "occurred_at": occurred_at,
            "amount_paise": amount_paise,
            "customer_ref": _clean_str(raw.get("customer_ref") or raw.get("customer_external_ref")),
            "customer_name": _clean_str(raw.get("customer_name")),
            "supplier_ref": _clean_str(raw.get("supplier_ref") or raw.get("supplier_external_ref")),
            "supplier_name": _clean_str(raw.get("supplier_name")),
            "invoice_number": _clean_str(raw.get("invoice_number")),
        },
    )


def _resolve_customer(db: Session, *, business_id: int, party_id: int | None, party_ref: str | None, party_name: str | None) -> Customer:
    if party_id is not None:
        return get_customer(db, business_id=business_id, customer_id=party_id)
    if party_ref:
        c = db.scalar(select(Customer).where(Customer.business_id == business_id, Customer.external_ref == party_ref))
        if c:
            return c
    if party_name:
        c = db.scalar(select(Customer).where(Customer.business_id == business_id, func.lower(Customer.name) == party_name.lower()))
        if c:
            return c
    raise ValueError(f"Referenced customer not found for this business ({party_ref or party_name or party_id})")


def _resolve_supplier(db: Session, *, business_id: int, party_id: int | None, party_ref: str | None, party_name: str | None) -> Supplier:
    if party_id is not None:
        return get_supplier(db, business_id=business_id, supplier_id=party_id)
    if party_ref:
        s = db.scalar(select(Supplier).where(Supplier.business_id == business_id, Supplier.external_ref == party_ref))
        if s:
            return s
    if party_name:
        s = db.scalar(select(Supplier).where(Supplier.business_id == business_id, func.lower(Supplier.name) == party_name.lower()))
        if s:
            return s
    raise ValueError(f"Referenced supplier not found for this business ({party_ref or party_name or party_id})")


def _resolve_invoice(db: Session, *, business_id: int, invoice_number: str) -> Invoice:
    inv = db.scalar(select(Invoice).where(Invoice.business_id == business_id, Invoice.invoice_number == invoice_number))
    if not inv:
        raise ValueError(f"Referenced invoice '{invoice_number}' not found for this business")
    return inv


def _classify_existing_record(db: Session, *, business_id: int, norm: NormalizedRecord) -> str:
    """Return 'new', 'duplicate', or 'conflict'."""
    rt = norm.record_type
    d = norm.data

    if rt == "customer":
        existing = None
        if d["external_ref"]:
            existing = db.scalar(select(Customer).where(Customer.business_id == business_id, Customer.external_ref == d["external_ref"]))
        if not existing:
            existing = db.scalar(select(Customer).where(Customer.business_id == business_id, func.lower(Customer.name) == d["name"].lower()))
        if not existing:
            return "new"
        same_ext = (d["external_ref"] is None or existing.external_ref is None or existing.external_ref == d["external_ref"])
        same_email = (d["email"] is None or existing.email is None or existing.email == d["email"])
        same_phone = (d["phone"] is None or existing.phone is None or existing.phone == d["phone"])
        if existing.name.lower() == d["name"].lower() and same_ext and same_email and same_phone:
            return "duplicate"
        return "conflict"

    if rt == "supplier":
        existing = None
        if d["external_ref"]:
            existing = db.scalar(select(Supplier).where(Supplier.business_id == business_id, Supplier.external_ref == d["external_ref"]))
        if not existing:
            existing = db.scalar(select(Supplier).where(Supplier.business_id == business_id, func.lower(Supplier.name) == d["name"].lower()))
        if not existing:
            return "new"
        same_ext = (d["external_ref"] is None or existing.external_ref is None or existing.external_ref == d["external_ref"])
        same_email = (d["email"] is None or existing.email is None or existing.email == d["email"])
        same_phone = (d["phone"] is None or existing.phone is None or existing.phone == d["phone"])
        if existing.name.lower() == d["name"].lower() and same_ext and same_email and same_phone:
            return "duplicate"
        return "conflict"

    if rt == "invoice":
        by_ref = db.scalar(select(Invoice).where(Invoice.business_id == business_id, Invoice.source_ref == norm.source_ref))
        by_num = db.scalar(select(Invoice).where(Invoice.business_id == business_id, Invoice.invoice_number == d["invoice_number"]))
        existing = by_ref or by_num
        if not existing:
            return "new"
        if (
            existing.invoice_number == d["invoice_number"]
            and existing.direction == d["direction"]
            and existing.total_paise == d["total_paise"]
            and existing.issue_date == d["issue_date"]
            and existing.due_date == d["due_date"]
            and existing.currency == d["currency"]
        ):
            return "duplicate"
        return "conflict"

    if rt == "payment":
        by_ref = db.scalar(select(Payment).where(Payment.business_id == business_id, Payment.source_ref == norm.source_ref))
        if by_ref:
            if (
                by_ref.direction == d["direction"]
                and by_ref.amount_paise == d["amount_paise"]
                and by_ref.payment_date == d["payment_date"]
            ):
                return "duplicate"
            return "conflict"
        if d["reference"]:
            by_utr = db.scalar(
                select(Payment).where(
                    Payment.business_id == business_id,
                    Payment.direction == d["direction"],
                    Payment.reference == d["reference"],
                    Payment.payment_date == d["payment_date"],
                    Payment.amount_paise == d["amount_paise"],
                )
            )
            if by_utr:
                return "duplicate"
        return "new"

    if rt == "delivery":
        by_ref = db.scalar(select(Delivery).where(Delivery.business_id == business_id, Delivery.source_ref == norm.source_ref))
        if not by_ref:
            return "new"
        if by_ref.status == d["status"] and by_ref.promised_date == d["promised_date"] and by_ref.actual_date == d["actual_date"]:
            return "duplicate"
        return "conflict"

    if rt == "dispute":
        by_ref = db.scalar(select(Dispute).where(Dispute.business_id == business_id, Dispute.source_ref == norm.source_ref))
        if not by_ref:
            return "new"
        if by_ref.reason == d["reason"] and by_ref.disputed_amount_paise == d["disputed_amount_paise"]:
            return "duplicate"
        return "conflict"

    if rt == "event":
        by_ref = db.scalar(select(FinancialEvent).where(FinancialEvent.business_id == business_id, FinancialEvent.source_ref == norm.source_ref))
        if not by_ref:
            return "new"
        if by_ref.event_type == d["event_type"] and by_ref.title == d["title"] and by_ref.amount_paise == d["amount_paise"]:
            return "duplicate"
        return "conflict"

    return "new"


def _insert_record(db: Session, *, business_id: int, norm: NormalizedRecord) -> None:
    rt = norm.record_type
    d = norm.data

    if rt == "customer":
        create_customer(db, business_id=business_id, name=d["name"], external_ref=d["external_ref"], email=d["email"], phone=d["phone"])
        return

    if rt == "supplier":
        create_supplier(db, business_id=business_id, name=d["name"], external_ref=d["external_ref"], email=d["email"], phone=d["phone"])
        return

    if rt == "invoice":
        cust_id = None
        supp_id = None
        if d["direction"] == "RECEIVABLE":
            cust_id = _resolve_customer(db, business_id=business_id, party_id=d["party_id"], party_ref=d["party_ref"], party_name=d["party_name"]).id
        else:
            supp_id = _resolve_supplier(db, business_id=business_id, party_id=d["party_id"], party_ref=d["party_ref"], party_name=d["party_name"]).id
        create_invoice(
            db,
            business_id=business_id,
            direction=d["direction"],
            customer_id=cust_id,
            supplier_id=supp_id,
            invoice_number=d["invoice_number"],
            issue_date=d["issue_date"],
            due_date=d["due_date"],
            currency=d["currency"],
            subtotal_paise=d["subtotal_paise"],
            tax_paise=d["tax_paise"],
            total_paise=d["total_paise"],
            status=d["status"],
            source="import",
            source_ref=norm.source_ref,
            verification_status="verified",
            notes=d["notes"],
            items=d["items"],
        )
        return

    if rt == "payment":
        cust_id = None
        supp_id = None
        if d["direction"] == "RECEIVED":
            cust_id = _resolve_customer(db, business_id=business_id, party_id=d["party_id"], party_ref=d["party_ref"], party_name=d["party_name"]).id
        else:
            supp_id = _resolve_supplier(db, business_id=business_id, party_id=d["party_id"], party_ref=d["party_ref"], party_name=d["party_name"]).id
        allocs = []
        if d["invoice_number"]:
            inv = _resolve_invoice(db, business_id=business_id, invoice_number=d["invoice_number"])
            alloc_amt = d["allocated_paise"] if d["allocated_paise"] is not None else d["amount_paise"]
            allocs.append({"invoice_id": inv.id, "amount_paise": alloc_amt})
        create_payment(
            db,
            business_id=business_id,
            direction=d["direction"],
            customer_id=cust_id,
            supplier_id=supp_id,
            amount_paise=d["amount_paise"],
            payment_date=d["payment_date"],
            method=d["method"],
            reference=d["reference"],
            status=d["status"],
            source="import",
            source_ref=norm.source_ref,
            notes=d["notes"],
            allocations=allocs,
        )
        return

    if rt == "delivery":
        supp = _resolve_supplier(db, business_id=business_id, party_id=d["party_id"], party_ref=d["party_ref"], party_name=d["party_name"])
        inv_id = _resolve_invoice(db, business_id=business_id, invoice_number=d["invoice_number"]).id if d["invoice_number"] else None
        db.add(
            Delivery(
                business_id=business_id,
                supplier_id=supp.id,
                related_invoice_id=inv_id,
                promised_date=d["promised_date"],
                actual_date=d["actual_date"],
                status=d["status"],
                notes=d["notes"],
                source="import",
                source_ref=norm.source_ref,
            )
        )
        db.flush()
        return

    if rt == "dispute":
        inv = _resolve_invoice(db, business_id=business_id, invoice_number=d["invoice_number"])
        db.add(
            Dispute(
                business_id=business_id,
                invoice_id=inv.id,
                customer_id=inv.customer_id,
                supplier_id=inv.supplier_id,
                reason=d["reason"],
                disputed_amount_paise=d["disputed_amount_paise"],
                status=d["status"],
                opened_at=d["opened_at"],
                resolution_note=d["resolution_note"],
                source="import",
                source_ref=norm.source_ref,
            )
        )
        db.flush()
        return

    if rt == "event":
        cust_id = None
        supp_id = None
        inv_id = None
        if d["customer_ref"] or d["customer_name"]:
            cust_id = _resolve_customer(db, business_id=business_id, party_id=None, party_ref=d["customer_ref"], party_name=d["customer_name"]).id
        if d["supplier_ref"] or d["supplier_name"]:
            supp_id = _resolve_supplier(db, business_id=business_id, party_id=None, party_ref=d["supplier_ref"], party_name=d["supplier_name"]).id
        if d["invoice_number"]:
            inv_id = _resolve_invoice(db, business_id=business_id, invoice_number=d["invoice_number"]).id
        entity_type = "invoice" if inv_id else ("customer" if cust_id else ("supplier" if supp_id else "business"))
        entity_id = inv_id or cust_id or supp_id or business_id
        create_financial_event(
            db,
            business_id=business_id,
            event_type=d["event_type"],
            entity_type=entity_type,
            entity_id=entity_id,
            customer_id=cust_id,
            supplier_id=supp_id,
            invoice_id=inv_id,
            amount_paise=d["amount_paise"],
            occurred_at=d["occurred_at"],
            title=d["title"],
            description=d["description"],
            source="import",
            source_ref=norm.source_ref,
            verification_status="verified",
        )


def validate_import_dataset(
    db: Session,
    *,
    business_id: int,
    content: bytes,
    filename: str | None = None,
    content_type: str | None = None,
    source_type: str | None = None,
    default_record_type: str | None = None,
) -> ImportReport:
    fmt, parsed = parse_import_bytes(
        content,
        filename=filename,
        content_type=content_type,
        source_type=source_type,
        default_record_type=default_record_type,
    )
    report = ImportReport(
        status="validated",
        source_name=filename or f"upload.{fmt}",
        source_type=fmt,
        total_received=len(parsed),
        started_at=utcnow(),
    )

    seen_refs: dict[tuple[str, str], str] = {}
    seen_invoices: dict[str, str] = {}
    valid_count = 0

    for rec in parsed:
        try:
            norm = _normalize_record(rec)
        except ValueError as exc:
            report.rejected += 1
            report.errors.append({"row": rec.row_index, "record_type": rec.record_type, "kind": "validation", "error": str(exc)})
            continue

        ref_key = (norm.record_type, norm.source_ref)
        if ref_key in seen_refs:
            if seen_refs[ref_key] == norm.fingerprint:
                report.skipped_duplicates += 1
            else:
                report.conflicts += 1
                report.errors.append({"row": rec.row_index, "record_type": norm.record_type, "kind": "conflict", "error": f"Conflicting duplicate source_ref '{norm.source_ref}' in dataset"})
            continue
        seen_refs[ref_key] = norm.fingerprint

        if norm.record_type == "invoice":
            inv_num = norm.data["invoice_number"]
            if inv_num in seen_invoices:
                if seen_invoices[inv_num] == norm.fingerprint:
                    report.skipped_duplicates += 1
                else:
                    report.conflicts += 1
                    report.errors.append({"row": rec.row_index, "record_type": "invoice", "kind": "conflict", "error": f"Conflicting duplicate invoice_number '{inv_num}' in dataset"})
                continue
            seen_invoices[inv_num] = norm.fingerprint

        outcome = _classify_existing_record(db, business_id=business_id, norm=norm)
        if outcome == "duplicate":
            report.skipped_duplicates += 1
        elif outcome == "conflict":
            report.conflicts += 1
            report.errors.append({"row": rec.row_index, "record_type": norm.record_type, "kind": "conflict", "error": f"Record conflicts with existing data (source_ref={norm.source_ref})"})
        else:
            valid_count += 1

    report.inserted = valid_count  # preview of would-be inserts
    report.completed_at = utcnow()
    if report.rejected > 0 or report.conflicts > 0:
        report.status = "partial_valid" if valid_count > 0 else "invalid"
    return report


def execute_import_dataset(
    db: Session,
    *,
    business_id: int,
    actor_user_id: int | None,
    content: bytes,
    filename: str | None = None,
    content_type: str | None = None,
    source_type: str | None = None,
    default_record_type: str | None = None,
    memory_service: Any | None = None,
) -> ImportReport:
    fmt, parsed = parse_import_bytes(
        content,
        filename=filename,
        content_type=content_type,
        source_type=source_type,
        default_record_type=default_record_type,
    )
    safe_name = (filename or f"upload.{fmt}")[:255]
    batch = IngestionBatch(
        business_id=business_id,
        source_name=safe_name,
        source_type=fmt,
        status="started",
        started_at=utcnow(),
    )
    db.add(batch)
    db.flush()

    report = ImportReport(
        batch_id=batch.id,
        source_name=safe_name,
        source_type=fmt,
        total_received=len(parsed),
        started_at=batch.started_at,
    )

    normalized: list[NormalizedRecord] = []
    for rec in parsed:
        try:
            normalized.append(_normalize_record(rec))
        except ValueError as exc:
            report.rejected += 1
            report.errors.append({"row": rec.row_index, "record_type": rec.record_type, "kind": "validation", "error": str(exc)})

    # Sort by dependency order while preserving original row order within each type.
    normalized.sort(key=lambda r: (_PROCESSING_ORDER.get(r.record_type, 99), r.row_index))

    seen_refs: dict[tuple[str, str], str] = {}
    seen_invoices: dict[str, str] = {}

    for norm in normalized:
        ref_key = (norm.record_type, norm.source_ref)
        if ref_key in seen_refs:
            if seen_refs[ref_key] == norm.fingerprint:
                report.skipped_duplicates += 1
            else:
                report.conflicts += 1
                report.errors.append({"row": norm.row_index, "record_type": norm.record_type, "kind": "conflict", "error": f"Conflicting duplicate source_ref '{norm.source_ref}' in dataset"})
            continue
        seen_refs[ref_key] = norm.fingerprint

        if norm.record_type == "invoice":
            inv_num = norm.data["invoice_number"]
            if inv_num in seen_invoices:
                if seen_invoices[inv_num] == norm.fingerprint:
                    report.skipped_duplicates += 1
                else:
                    report.conflicts += 1
                    report.errors.append({"row": norm.row_index, "record_type": "invoice", "kind": "conflict", "error": f"Conflicting duplicate invoice_number '{inv_num}' in dataset"})
                continue
            seen_invoices[inv_num] = norm.fingerprint

        outcome = _classify_existing_record(db, business_id=business_id, norm=norm)
        if outcome == "duplicate":
            report.skipped_duplicates += 1
            continue
        if outcome == "conflict":
            report.conflicts += 1
            report.errors.append({"row": norm.row_index, "record_type": norm.record_type, "kind": "conflict", "error": f"Record conflicts with existing data (source_ref={norm.source_ref})"})
            continue

        try:
            with db.begin_nested():
                _insert_record(db, business_id=business_id, norm=norm)
            report.inserted += 1
        except (ValueError, TenantAccessError, LookupError, SQLAlchemyError) as exc:
            report.rejected += 1
            err_msg = str(exc) if isinstance(exc, (ValueError, TenantAccessError, LookupError)) else "Database constraint violation"
            report.errors.append({"row": norm.row_index, "record_type": norm.record_type, "kind": "insert_error", "error": err_msg})

    if report.rejected == 0 and report.conflicts == 0:
        report.status = "completed"
    elif report.inserted > 0 or report.skipped_duplicates > 0:
        report.status = "partial_success" if report.inserted > 0 else "failed"
    else:
        report.status = "failed"

    report.completed_at = utcnow()
    batch.status = report.status
    batch.completed_at = report.completed_at
    batch.counts_json = json.dumps({
        "total_received": report.total_received,
        "inserted": report.inserted,
        "skipped_duplicates": report.skipped_duplicates,
        "rejected": report.rejected,
        "conflicts": report.conflicts,
    })
    batch.errors_json = json.dumps(report.errors[:100])

    record_audit_event(
        db,
        business_id=business_id,
        actor_user_id=actor_user_id,
        action="DATASET_IMPORT",
        entity_type="ingestion_batch",
        entity_id=batch.id,
        details={
            "source_name": safe_name,
            "source_type": fmt,
            "status": report.status,
            "total_received": report.total_received,
            "inserted": report.inserted,
            "skipped_duplicates": report.skipped_duplicates,
            "rejected": report.rejected,
            "conflicts": report.conflicts,
        },
    )

    try:
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception("Dataset import commit failed for business %s", business_id)
        raise RuntimeError("Database transaction failed during import; no records were saved.") from exc

    # Memory retention ONLY after DB commit succeeds, and ONLY if new records were inserted.
    if report.inserted > 0 and memory_service is not None:
        if not getattr(memory_service, "configured", False):
            report.memory_sync = {"status": "skipped", "detail": "Hindsight is not configured."}
        else:
            try:
                sync_res = memory_service.sync_business(db, business_id=business_id)
                db.commit()
                if sync_res.get("failed", 0) > 0 or sync_res.get("available") is False:
                    report.memory_sync = {
                        "status": "failed",
                        "retained": sync_res.get("retained", 0),
                        "failed": sync_res.get("failed", 0),
                        "detail": "Financial records were saved, but Hindsight memory retention encountered failures. Retry from Memory Sync.",
                    }
                    report.warnings.append("Some records could not be retained in Hindsight memory. Database records are intact; retry sync later.")
                else:
                    report.memory_sync = {
                        "status": "synced",
                        "retained": sync_res.get("retained", 0),
                        "skipped": sync_res.get("skipped", 0),
                    }
            except Exception as exc:
                db.rollback()
                logger.warning("Post-import Hindsight sync failed: %s", type(exc).__name__)
                report.memory_sync = {
                    "status": "failed",
                    "detail": "Financial records were saved, but Hindsight memory retention failed. Retry from Memory Sync.",
                }
                report.warnings.append("Hindsight memory retention failed after database commit. Retry sync from the Intelligence page.")
    else:
        report.memory_sync = {"status": "not_needed", "detail": "No new records inserted."}

    return report
