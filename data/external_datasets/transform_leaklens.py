from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
RAW_SQL_PATH = BASE_DIR / "raw" / "leaklens_ripplecash.sql"
PROCESSED_JSON_PATH = BASE_DIR / "processed" / "leaklens_ripplecash.json"


def _open_readonly_source(sql_path: Path = RAW_SQL_PATH, db_path: Path | None = None) -> sqlite3.Connection:
    if db_path is not None:
        con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        return con
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript(sql_path.read_text(encoding="utf-8"))
    return con


def transform_leaklens_to_wasool_json(
    *,
    sql_path: Path = RAW_SQL_PATH,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Deterministically map LeakLens + RippleCash SQLite data to Wasool Phase 6 import JSON.

    Preserves source identifiers via `LL-*` external_ref / source_ref values.
    Does not fabricate missing financial fields; currency is INR as documented in the source SQL.
    """
    con = _open_readonly_source(sql_path=sql_path, db_path=db_path)
    try:
        customers: list[dict[str, Any]] = []
        for r in con.execute("SELECT customer_id, name, segment, payment_terms_days FROM customers ORDER BY customer_id"):
            customers.append({
                "external_ref": f"LL-CUST-{r['customer_id']}",
                "name": r["name"],
                "source_ref": f"ll:customer:{r['customer_id']}",
            })

        suppliers: list[dict[str, Any]] = []
        for r in con.execute("SELECT supplier_id, name, category, payment_terms_days, contract_ref FROM suppliers ORDER BY supplier_id"):
            suppliers.append({
                "external_ref": f"LL-SUP-{r['supplier_id']}",
                "name": r["name"],
                "source_ref": f"ll:supplier:{r['supplier_id']}",
            })

        rates = {
            r["rate_id"]: r["agreed_unit_price_paise"]
            for r in con.execute("SELECT rate_id, agreed_unit_price_paise FROM contract_rates")
        }
        flags_by_line = {}
        for f in con.execute("SELECT line_id, flag_type, expected_paise, actual_paise, note FROM discrepancy_flags WHERE line_id IS NOT NULL"):
            flags_by_line[f["line_id"]] = dict(f)

        invoices: list[dict[str, Any]] = []
        sup_inv_by_id: dict[int, dict[str, Any]] = {}
        sup_inv_by_po: dict[int, str] = {}

        # Supplier (PAYABLE) invoices
        for inv in con.execute("SELECT * FROM supplier_invoices ORDER BY invoice_id"):
            iid = inv["invoice_id"]
            if inv["po_id"] is not None and inv["po_id"] not in sup_inv_by_po:
                sup_inv_by_po[inv["po_id"]] = inv["invoice_no"]

            lines_raw = con.execute("SELECT * FROM invoice_lines WHERE invoice_id = ? ORDER BY line_id", (iid,)).fetchall()
            items: list[dict[str, Any]] = []
            credit_notes: list[str] = []

            for l in lines_raw:
                amt = int(l["amount_paise"])
                if amt < 0 or l["line_type"] == "credit":
                    # Wasool InvoiceItem requires non-negative amounts; record credit adjustment in invoice notes.
                    credit_notes.append(f"{l['description']} ({amt} paise)")
                    continue
                lt = str(l["line_type"]).upper()
                charge_type = "NORMAL" if lt == "GOODS" else lt
                qty_int = max(1, int(round(float(l["qty"]))))
                unit_p = int(l["unit_price_paise"])
                expected_p = rates.get(l["rate_id"]) if l["rate_id"] is not None else (0 if charge_type != "NORMAL" else None)
                flag_info = flags_by_line.get(l["line_id"])
                is_disc = bool(flag_info is not None or (charge_type != "NORMAL" and l["rate_id"] is None))
                items.append({
                    "description": l["description"],
                    "quantity": qty_int,
                    "expected_unit_price_paise": expected_p,
                    "actual_unit_price_paise": unit_p,
                    "line_total_paise": amt,
                    "charge_type": charge_type,
                    "is_discrepancy_flag": is_disc,
                    "source_ref": f"ll:invline:{l['line_id']}",
                })

            note_parts = []
            if inv["status"] == "pending_review":
                note_parts.append("Source status: pending_review")
            if credit_notes:
                note_parts.append("Credit lines: " + "; ".join(credit_notes))

            status_map = {
                "paid": "paid",
                "approved": "open",
                "pending_review": "open",
                "disputed": "disputed",
                "part_paid": "partially_paid",
            }
            rec = {
                "direction": "PAYABLE",
                "supplier_ref": f"LL-SUP-{inv['supplier_id']}",
                "invoice_number": inv["invoice_no"],
                "issue_date": inv["invoice_date"],
                "due_date": inv["due_date"],
                "currency": "INR",
                "subtotal_paise": int(inv["subtotal_paise"]),
                "tax_paise": int(inv["tax_paise"]),
                "total_paise": int(inv["total_paise"]),
                "status": status_map.get(inv["status"], "open"),
                "notes": " | ".join(note_parts) if note_parts else None,
                "source_ref": f"ll:sinv:{iid}",
                "items": items,
            }
            invoices.append(rec)
            sup_inv_by_id[iid] = rec

        # Customer (RECEIVABLE) invoices
        cust_inv_by_id: dict[int, dict[str, Any]] = {}
        for ci in con.execute("SELECT * FROM customer_invoices ORDER BY ci_id"):
            cid = ci["ci_id"]
            rec = {
                "direction": "RECEIVABLE",
                "customer_ref": f"LL-CUST-{ci['customer_id']}",
                "invoice_number": ci["invoice_no"],
                "issue_date": ci["invoice_date"],
                "due_date": ci["due_date"],
                "currency": "INR",
                "subtotal_paise": int(ci["total_paise"]),
                "tax_paise": 0,
                "total_paise": int(ci["total_paise"]),
                "status": ci["status"],
                "source_ref": f"ll:cinv:{cid}",
            }
            invoices.append(rec)
            cust_inv_by_id[cid] = rec

        payments: list[dict[str, Any]] = []
        for sp in con.execute("SELECT * FROM supplier_payments ORDER BY payment_id"):
            amt = int(sp["amount_paise"])
            if amt <= 0:
                # Zero-rupee offset entry (e.g. CL/2026/0007 fully credited); skip since Payment requires amount > 0.
                continue
            sinv = sup_inv_by_id[sp["invoice_id"]]
            payments.append({
                "direction": "PAID",
                "supplier_ref": sinv["supplier_ref"],
                "invoice_number": sinv["invoice_number"],
                "amount_paise": amt,
                "payment_date": sp["payment_date"],
                "currency": "INR",
                "method": str(sp["mode"] or "bank_transfer").lower(),
                "reference": f"LL-SPAY-{sp['payment_id']}",
                "notes": sp["note"],
                "source_ref": f"ll:spay:{sp['payment_id']}",
            })

        for cp in con.execute("SELECT * FROM customer_payments ORDER BY cp_id"):
            amt = int(cp["amount_paise"])
            if amt <= 0:
                continue
            cinv = cust_inv_by_id[cp["ci_id"]]
            payments.append({
                "direction": "RECEIVED",
                "customer_ref": cinv["customer_ref"],
                "invoice_number": cinv["invoice_number"],
                "amount_paise": amt,
                "payment_date": cp["payment_date"],
                "currency": "INR",
                "method": "bank_transfer",
                "reference": f"LL-CPAY-{cp['cp_id']}",
                "notes": cp["note"],
                "source_ref": f"ll:cpay:{cp['cp_id']}",
            })

        deliveries: list[dict[str, Any]] = []
        for d in con.execute("SELECT * FROM deliveries ORDER BY delivery_id"):
            inv_no = sup_inv_by_po.get(d["po_id"])
            deliveries.append({
                "supplier_ref": f"LL-SUP-{d['supplier_id']}",
                "invoice_number": inv_no,
                "promised_date": d["promised_date"],
                "actual_date": d["actual_date"],
                "status": "delayed" if int(d["delay_days"]) > 0 else "delivered",
                "notes": d["note"] or (f"Delayed by {d['delay_days']} day(s)" if int(d["delay_days"]) > 0 else None),
                "source_ref": f"ll:deliv:{d['delivery_id']}",
            })

        disputes: list[dict[str, Any]] = []
        for dp in con.execute("SELECT * FROM disputes ORDER BY dispute_id"):
            sinv = sup_inv_by_id[dp["invoice_id"]]
            disputes.append({
                "invoice_number": sinv["invoice_number"],
                "reason": f"{dp['issue_type']}: {dp['resolution_note'] or ''}".strip(),
                "disputed_amount_paise": int(dp["amount_disputed_paise"]),
                "status": str(dp["status"]).upper(),
                "opened_at": f"{dp['dispute_date']}T09:00:00",
                "resolution_note": dp["resolution_note"],
                "source_ref": f"ll:dispute:{dp['dispute_id']}",
            })

        events: list[dict[str, Any]] = []
        for ev in con.execute("SELECT * FROM cash_events ORDER BY event_id"):
            etype = str(ev["entity_type"])
            eid = ev["entity_id"]
            rec: dict[str, Any] = {
                "event_type": str(ev["event_type"]).upper(),
                "title": ev["description"][:280],
                "description": ev["description"],
                "occurred_at": f"{ev['event_date']}T09:00:00",
                "amount_paise": int(ev["amount_paise"]) if int(ev["amount_paise"]) > 0 else None,
                "source_ref": f"ll:event:{ev['event_id']}",
            }
            if etype == "customer_invoice" and eid in cust_inv_by_id:
                rec["customer_ref"] = cust_inv_by_id[eid]["customer_ref"]
                rec["invoice_number"] = cust_inv_by_id[eid]["invoice_number"]
            elif etype == "supplier_invoice" and eid in sup_inv_by_id:
                rec["supplier_ref"] = sup_inv_by_id[eid]["supplier_ref"]
                rec["invoice_number"] = sup_inv_by_id[eid]["invoice_number"]
            elif etype == "supplier" and eid is not None:
                rec["supplier_ref"] = f"LL-SUP-{eid}"
            events.append(rec)

        return {
            "customers": customers,
            "suppliers": suppliers,
            "invoices": invoices,
            "payments": payments,
            "deliveries": deliveries,
            "disputes": disputes,
            "events": events,
        }
    finally:
        con.close()


def main() -> int:
    payload = transform_leaklens_to_wasool_json()
    PROCESSED_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    PROCESSED_JSON_PATH.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    counts = {k: len(v) for k, v in payload.items()}
    print("Generated", PROCESSED_JSON_PATH, "with counts:", counts, "total:", sum(counts.values()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
