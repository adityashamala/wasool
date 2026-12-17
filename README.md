# Wasool

Wasool is an AI-powered financial intelligence system for SMEs.

Phase 4+5 (current): Phase 3 web app + Hindsight persistent memory (per-business bank, idempotent sync) + Groq-powered financial intelligence agent. The Intelligence page is a working chat workspace backed by real structured SQLite data and Hindsight memory retrieval (when configured). AI drafts/recommendations require human review.

## Local setup (Windows / PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env  # then set real values / local secrets
```

Minimum required env vars for app startup:
- `SECRET_KEY`
- `DATABASE_URL` (optional; defaults to local SQLite)

External API vars (`GROQ_API_KEY`, `GROQ_MODEL`, `HINDSIGHT_API_KEY`) are validated when AI/memory workflows are used (Phase 5+), not for DB-only Phase 2 flows.

## Phase 4/5 behavior

- **Hindsight memory**: one bank per business (`wasool-business-{business_id}`), derived from authenticated business context only.
- **Sync**: `POST /api/agent/memory/sync` retains meaningful financial records (invoices, payments, disputes, deliveries, meaningful events, repeated-charge patterns) into Hindsight and tracks idempotent sync state in SQLite (`memory_sync_records`). No full DB dump.
- **Agent**: `POST /api/agent/chat` uses Groq tool-calling with controlled, tenant-scoped tools over structured SQLite data and Hindsight recall. SQLite remains authoritative for balances/status calculations.
- **Safety**: AI output is evidence-backed and labels facts vs patterns/dependencies/recommendations. Drafts are never auto-sent and no financial records are mutated by chat.

## Run

```powershell
.\.venv\Scripts\python -m uvicorn main:app --reload
```

Then open `http://127.0.0.1:8000/`.

- `/login` — sign in (server-side session cookie)
- `/dashboard` — business overview (KPIs, attention, recent events)
- `/customers` — customer list + payment history/intelligence detail
- `/suppliers` — supplier list + invoice/charge/dispute/delivery evidence
- `/timeline` — financial events and recorded/possible relationships
- `/reports` — exportable CSV summaries from real records
- `/intelligence` — honest "coming soon" placeholder (no fake AI responses)

## Demo account (development seed only)

When `DEMO_MODE=true`, startup seeds a local demo business/user:
- Email: `owner@northstar.demo`
- Password: `WasoolDemo@123`

A second seeded business user exists for isolation testing:
- Email: `other@demo.test`
- Password: `OtherDemo@123`

These are development-only seeded credentials. Do not use them in production.

## Tests

```powershell
.\.venv\Scripts\python -m pytest -q
```
