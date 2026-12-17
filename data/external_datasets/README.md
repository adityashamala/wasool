# Wasool External Test Datasets

This directory stores vetted, safe, synthetic external datasets used to validate Wasool's Phase 6 ingestion pipeline, Phase 4 financial intelligence, and Phase 5/7 Hindsight + Groq grounding.

## Structure

- `raw/leaklens_ripplecash.sql` — Unmodified SQLite SQL dump of the fictional *LeakLens + RippleCash* dataset (`Deccan Precision Components Pvt Ltd`, Hyderabad; integer paise, ISO-8601 dates, zero real PII or secrets). Note: `.db` binary files are excluded by `.gitignore`, so the deterministic `.sql` dump is tracked instead.
- `transform_leaklens.py` — Read-only deterministic transformer that maps the SQLite schema into Wasool's Phase 6 JSON import format.
- `processed/leaklens_ripplecash.json` — Normalized 361-record dataset ready for `POST /api/imports/validate` and `POST /api/imports`.
- `manifests/dataset_manifest.json` — Metadata, record counts, transformation rules, and supported test scenarios.

## Regenerating the Processed Dataset

```powershell
.\.venv\Scripts\python.exe data\external_datasets\transform_leaklens.py
```

## Incompatible / Unmapped Source Tables

- `ripple_chains`, `ripple_links`, and `customer_orders` are not directly imported by Wasool's Phase 6 ingestion endpoint (which supports `customer`, `supplier`, `invoice`, `payment`, `delivery`, `dispute`, and `event`).
- Two negative credit `invoice_lines` (`-250000` and `-1800000` paise) are recorded in the parent invoice `notes`, and one zero-rupee offset entry (`supplier_payments.payment_id=40`) is omitted because Wasool enforces strictly positive payment amounts.
