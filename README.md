# Wasool

Wasool is an AI-powered financial intelligence system for SMEs.

Phase 3 (current): Phase 2 authenticated financial intelligence APIs + a FastAPI-served frontend web app (vanilla HTML/CSS/JS) for dashboard, customers, suppliers, timeline/relationships, reports, and an "Intelligence coming soon" placeholder. AI reasoning (Groq/Hindsight) is intentionally not connected in this phase.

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
