from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile, status
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pathlib import Path
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from agent_service import WasoolAgentService
from auth import (
    authenticate_user,
    clear_session_cookie,
    create_session,
    get_current_user,
    get_user_by_email,
    revoke_session,
    set_session_cookie,
)
from rate_limit import SlidingWindowRateLimiter
from config import get_settings
from database import SessionLocal, get_db, init_db
from data.demo_seed import seed_demo_data
from ingestion_service import ImportParseError, execute_import_dataset, validate_import_dataset
from memory_service import HindsightMemoryService
from models import Business, User
from repositories import (
    TenantAccessError,
    dashboard_summary,
    detect_repeated_supplier_charges,
    get_customer,
    get_customer_payment_intelligence,
    get_ingestion_batch,
    get_supplier,
    get_supplier_intelligence,
    list_audit_events,
    list_customers,
    list_deliveries,
    list_disputes,
    list_event_relationships,
    list_financial_events,
    list_ingestion_batches,
    list_invoices,
    list_payments,
    list_suppliers,
    record_audit_event,
    record_delivery_outcome,
    record_dispute_outcome,
    record_payment_outcome,
)
from schemas import (
    AgentChatRequest,
    AgentChatResponse,
    DeliveryOutcomeCreate,
    DisputeOutcomeCreate,
    LoginRequest,
    PaymentOutcomeCreate,
)

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings(require_external_apis=False)
    init_db()
    if settings.demo_mode:
        db = SessionLocal()
        try:
            seed_demo_data(db)
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
    # Shared services (clients are lazily created; safe when keys missing)
    _app.state.settings = settings
    _app.state.memory_service = HindsightMemoryService(settings)
    _app.state.agent_service = WasoolAgentService(settings)
    _app.state.rate_limiter = SlidingWindowRateLimiter()
    yield
    # best-effort cleanup
    for svc_mem in (_app.state.memory_service, getattr(_app.state.agent_service, "memory", None)):
        if svc_mem is not None:
            try:
                await svc_mem.aclose()
            except Exception:
                pass


app = FastAPI(title="Wasool API", version="0.4.0", lifespan=lifespan)


def _rate_limiter(request: Request) -> SlidingWindowRateLimiter:
    rl = getattr(request.app.state, "rate_limiter", None)
    if rl is None:
        rl = SlidingWindowRateLimiter()
        request.app.state.rate_limiter = rl
    return rl


@app.middleware("http")
async def _security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    return response


@app.exception_handler(SQLAlchemyError)
async def _sqlalchemy_exception_handler(_request: Request, exc: SQLAlchemyError):
    logger.exception("Unhandled database error: %s", type(exc).__name__)
    return JSONResponse(status_code=500, content={"detail": "A database error occurred. Please try again."})


@app.exception_handler(Exception)
async def _unhandled_exception_handler(_request: Request, exc: Exception):
    logger.exception("Unhandled server error: %s", type(exc).__name__)
    return JSONResponse(status_code=500, content={"detail": "An unexpected internal error occurred."})

FRONTEND_DIR = Path(__file__).resolve().parent / "frontend"
TEMPLATES_DIR = FRONTEND_DIR / "templates"
STATIC_DIR = FRONTEND_DIR / "static"
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _page(name: str):
    path = TEMPLATES_DIR / name
    if not path.exists():
        raise HTTPException(status_code=404, detail="Page not found")
    return FileResponse(str(path))


def _tenant_error(exc: TenantAccessError) -> HTTPException:
    # Do not leak whether resource belongs to another business.
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found")


@app.get("/")
def page_root():
    return _page("dashboard.html")


@app.get("/login")
def page_login():
    return _page("login.html")


@app.get("/dashboard")
def page_dashboard():
    return _page("dashboard.html")


@app.get("/customers")
def page_customers():
    return _page("customers.html")


@app.get("/suppliers")
def page_suppliers():
    return _page("suppliers.html")


@app.get("/timeline")
def page_timeline():
    return _page("timeline.html")


@app.get("/intelligence")
def page_intelligence():
    return _page("intelligence.html")


@app.get("/reports")
def page_reports():
    return _page("reports.html")


@app.get("/imports")
def page_imports():
    return _page("imports.html")


@app.get("/api/health")
def health() -> dict:
    settings = get_settings(require_external_apis=False)
    return {
        "status": "ok",
        "service": "wasool",
        "demo_mode": settings.demo_mode,
        "database_configured": bool(settings.database_url),
    }


@app.post("/api/auth/login")
def login(payload: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)) -> dict:
    client_ip = request.client.host if request.client else "unknown"
    _rate_limiter(request).check(bucket="login", key=f"{client_ip}:{payload.email.lower().strip()}", limit=20, window_seconds=60)
    user = authenticate_user(db, email=payload.email, password=payload.password)
    if not user:
        existing = get_user_by_email(db, email=payload.email)
        if existing:
            record_audit_event(
                db,
                business_id=existing.business_id,
                actor_user_id=existing.id,
                action="AUTH_LOGIN_FAILED",
                entity_type="user",
                entity_id=existing.id,
                details={"email": existing.email},
            )
            db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")
    token = create_session(db, user=user)
    record_audit_event(
        db,
        business_id=user.business_id,
        actor_user_id=user.id,
        action="AUTH_LOGIN_SUCCESS",
        entity_type="user",
        entity_id=user.id,
        details={"email": user.email},
    )
    db.commit()
    set_session_cookie(response, token)
    biz = db.get(Business, user.business_id)
    return {
        "ok": True,
        "user": {"id": user.id, "business_id": user.business_id, "business_name": biz.name if biz else None, "email": user.email, "role": user.role},
    }


@app.post("/api/auth/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)) -> dict:
    token = request.cookies.get("wasool_session")
    if token:
        try:
            u = get_current_user(request, db)
            record_audit_event(
                db,
                business_id=u.business_id,
                actor_user_id=u.id,
                action="AUTH_LOGOUT",
                entity_type="user",
                entity_id=u.id,
            )
        except HTTPException:
            pass
        revoke_session(db, token=token)
        db.commit()
    clear_session_cookie(response)
    return {"ok": True}


@app.get("/api/auth/me")
def me(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    from models import Business
    biz = db.get(Business, current_user.business_id)
    return {
        "id": current_user.id,
        "business_id": current_user.business_id,
        "business_name": biz.name if biz else None,
        "email": current_user.email,
        "role": current_user.role,
        "is_active": current_user.is_active,
    }


@app.get("/api/customers")
def api_list_customers(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)) -> list[dict]:
    return [
        {"id": c.id, "business_id": c.business_id, "name": c.name, "external_ref": c.external_ref}
        for c in list_customers(db, business_id=current_user.business_id)
    ]


@app.get("/api/suppliers")
def api_list_suppliers(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)) -> list[dict]:
    return [
        {"id": s.id, "business_id": s.business_id, "name": s.name, "external_ref": s.external_ref}
        for s in list_suppliers(db, business_id=current_user.business_id)
    ]


@app.get("/api/customers/{customer_id}")
def api_get_customer(customer_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)) -> dict:
    try:
        c = get_customer(db, business_id=current_user.business_id, customer_id=customer_id)
        return {"id": c.id, "business_id": c.business_id, "name": c.name, "external_ref": c.external_ref, "email": c.email, "phone": c.phone}
    except TenantAccessError as exc:
        raise _tenant_error(exc) from exc


@app.get("/api/suppliers/{supplier_id}")
def api_get_supplier(supplier_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)) -> dict:
    try:
        s = get_supplier(db, business_id=current_user.business_id, supplier_id=supplier_id)
        return {"id": s.id, "business_id": s.business_id, "name": s.name, "external_ref": s.external_ref, "email": s.email, "phone": s.phone}
    except TenantAccessError as exc:
        raise _tenant_error(exc) from exc


@app.get("/api/invoices")
def api_invoices(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)) -> list[dict]:
    rows = list_invoices(db, business_id=current_user.business_id)
    from repositories import invoice_paid_paise, invoice_outstanding_paise, effective_invoice_status
    out = []
    for inv in rows:
        paid = invoice_paid_paise(db, business_id=current_user.business_id, invoice_id=inv.id)
        outstanding = invoice_outstanding_paise(db, business_id=current_user.business_id, invoice_id=inv.id)
        out.append({
            "id": inv.id,
            "direction": inv.direction,
            "customer_id": inv.customer_id,
            "supplier_id": inv.supplier_id,
            "invoice_number": inv.invoice_number,
            "issue_date": inv.issue_date.isoformat(),
            "due_date": inv.due_date.isoformat(),
            "total_paise": inv.total_paise,
            "paid_paise": paid,
            "outstanding_paise": outstanding,
            "status": effective_invoice_status(inv, allocated_paise=paid),
        })
    return out


@app.get("/api/payments")
def api_payments(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)) -> list[dict]:
    return [{
        "id": p.id, "direction": p.direction, "customer_id": p.customer_id, "supplier_id": p.supplier_id,
        "amount_paise": p.amount_paise, "payment_date": p.payment_date.isoformat(), "method": p.method,
        "reference": p.reference, "status": p.status
    } for p in list_payments(db, business_id=current_user.business_id)]


@app.get("/api/disputes")
def api_disputes(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)) -> list[dict]:
    return [{
        "id": d.id, "invoice_id": d.invoice_id, "customer_id": d.customer_id, "supplier_id": d.supplier_id,
        "reason": d.reason, "disputed_amount_paise": d.disputed_amount_paise, "status": d.status,
        "opened_at": d.opened_at.isoformat() if d.opened_at else None,
        "resolved_at": d.resolved_at.isoformat() if d.resolved_at else None,
        "resolution_note": d.resolution_note
    } for d in list_disputes(db, business_id=current_user.business_id)]


@app.get("/api/deliveries")
def api_deliveries(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)) -> list[dict]:
    return [{
        "id": d.id, "supplier_id": d.supplier_id, "related_invoice_id": d.related_invoice_id,
        "promised_date": d.promised_date.isoformat() if d.promised_date else None,
        "actual_date": d.actual_date.isoformat() if d.actual_date else None,
        "status": d.status, "notes": d.notes
    } for d in list_deliveries(db, business_id=current_user.business_id)]


@app.get("/api/customers/{customer_id}/payment-history")
def api_customer_payment_history(
    customer_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)
) -> dict:
    try:
        return get_customer_payment_intelligence(db, business_id=current_user.business_id, customer_id=customer_id)
    except TenantAccessError as exc:
        raise _tenant_error(exc) from exc


@app.get("/api/suppliers/{supplier_id}/invoice-history")
def api_supplier_invoice_history(
    supplier_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)
) -> dict:
    try:
        return get_supplier_intelligence(db, business_id=current_user.business_id, supplier_id=supplier_id)
    except TenantAccessError as exc:
        raise _tenant_error(exc) from exc


@app.get("/api/suppliers/{supplier_id}/repeated-charges")
def api_supplier_repeated_charges(
    supplier_id: int,
    min_occurrences: int = 2,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    try:
        findings = detect_repeated_supplier_charges(
            db, business_id=current_user.business_id, supplier_id=supplier_id, min_occurrences=min_occurrences
        )
        return {"supplier_id": supplier_id, "findings": findings}
    except TenantAccessError as exc:
        raise _tenant_error(exc) from exc


@app.get("/api/events")
def api_events(
    customer_id: int | None = None,
    supplier_id: int | None = None,
    event_type: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[dict]:
    events = list_financial_events(
        db,
        business_id=current_user.business_id,
        customer_id=customer_id,
        supplier_id=supplier_id,
        event_type=event_type,
    )
    return [
        {
            "id": e.id,
            "event_type": e.event_type,
            "entity_type": e.entity_type,
            "entity_id": e.entity_id,
            "customer_id": e.customer_id,
            "supplier_id": e.supplier_id,
            "invoice_id": e.invoice_id,
            "payment_id": e.payment_id,
            "delivery_id": e.delivery_id,
            "dispute_id": e.dispute_id,
            "amount_paise": e.amount_paise,
            "occurred_at": e.occurred_at.isoformat(),
            "title": e.title,
            "description": e.description,
            "verification_status": e.verification_status,
        }
        for e in events
    ]


@app.get("/api/events/relationships")
def api_event_relationships(
    db: Session = Depends(get_db), current_user: User = Depends(get_current_user)
) -> list[dict]:
    rels = list_event_relationships(db, business_id=current_user.business_id)
    return [
        {
            "id": r.id,
            "from_event_id": r.from_event_id,
            "to_event_id": r.to_event_id,
            "relationship_type": r.relationship_type,
            "confidence_label": r.confidence_label,
            "evidence_text": r.evidence_text,
            "evidence_source_ref": r.evidence_source_ref,
            "created_by": r.created_by,
        }
        for r in rels
    ]


@app.post("/api/payments/outcomes")
def api_record_payment_outcome(
    payload: PaymentOutcomeCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    try:
        event = record_payment_outcome(
            db,
            business_id=current_user.business_id,
            payment_id=payload.payment_id,
            outcome=payload.outcome,
            notes=payload.notes,
            occurred_at=payload.occurred_at,
            evidence_source_ref=payload.evidence_source_ref,
        )
        record_audit_event(
            db,
            business_id=current_user.business_id,
            actor_user_id=current_user.id,
            action="PAYMENT_OUTCOME_RECORDED",
            entity_type="payment",
            entity_id=payload.payment_id,
            details={"outcome": payload.outcome, "event_id": event.id},
        )
        db.commit()
        return {"ok": True, "event_id": event.id, "event_type": event.event_type}
    except TenantAccessError as exc:
        db.rollback()
        raise _tenant_error(exc) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/disputes/outcomes")
def api_record_dispute_outcome(
    payload: DisputeOutcomeCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    try:
        event = record_dispute_outcome(
            db,
            business_id=current_user.business_id,
            dispute_id=payload.dispute_id,
            outcome=payload.outcome,
            notes=payload.notes,
            occurred_at=payload.occurred_at,
            evidence_source_ref=payload.evidence_source_ref,
            resolved_amount_paise=payload.resolved_amount_paise,
        )
        record_audit_event(
            db,
            business_id=current_user.business_id,
            actor_user_id=current_user.id,
            action="DISPUTE_OUTCOME_RECORDED",
            entity_type="dispute",
            entity_id=payload.dispute_id,
            details={"outcome": payload.outcome, "event_id": event.id},
        )
        db.commit()
        return {"ok": True, "event_id": event.id, "event_type": event.event_type, "dispute_id": payload.dispute_id}
    except TenantAccessError as exc:
        db.rollback()
        raise _tenant_error(exc) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/deliveries/outcomes")
def api_record_delivery_outcome(
    payload: DeliveryOutcomeCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    try:
        event = record_delivery_outcome(
            db,
            business_id=current_user.business_id,
            delivery_id=payload.delivery_id,
            outcome=payload.outcome,
            actual_date=payload.actual_date,
            notes=payload.notes,
            occurred_at=payload.occurred_at,
            evidence_source_ref=payload.evidence_source_ref,
        )
        record_audit_event(
            db,
            business_id=current_user.business_id,
            actor_user_id=current_user.id,
            action="DELIVERY_OUTCOME_RECORDED",
            entity_type="delivery",
            entity_id=payload.delivery_id,
            details={"outcome": payload.outcome, "event_id": event.id},
        )
        db.commit()
        return {"ok": True, "event_id": event.id, "event_type": event.event_type, "delivery_id": payload.delivery_id}
    except TenantAccessError as exc:
        db.rollback()
        raise _tenant_error(exc) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc



def _agent_service(request: Request) -> WasoolAgentService:
    svc = getattr(request.app.state, "agent_service", None)
    if svc is None:
        svc = WasoolAgentService(get_settings(require_external_apis=False))
        request.app.state.agent_service = svc
    return svc


def _memory_service(request: Request) -> HindsightMemoryService:
    svc = getattr(request.app.state, "memory_service", None)
    if svc is None:
        svc = HindsightMemoryService(get_settings(require_external_apis=False))
        request.app.state.memory_service = svc
    return svc


@app.get("/api/agent/status")
def api_agent_status(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    svc = _agent_service(request)
    biz = db.get(Business, current_user.business_id)
    try:
        status_payload = svc.status(db, business_id=current_user.business_id, business_name=biz.name if biz else None)
        # include memory sync status (non-secret)
        status_payload["memory_sync"] = svc.memory.status(db, business_id=current_user.business_id)
        return status_payload
    except Exception:
        logger.exception("Agent status check failed")
        return {
            "agent": {"available": False, "detail": "Status check failed."},
            "groq": {"configured": False, "available": False, "detail": "Status check failed."},
            "hindsight": {"configured": False, "available": False, "detail": "Status check failed."},
        }


@app.post("/api/agent/chat", response_model=AgentChatResponse)
def api_agent_chat(
    payload: AgentChatRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    _rate_limiter(request).check(bucket="agent_chat", key=f"biz:{current_user.business_id}:user:{current_user.id}", limit=20, window_seconds=60)
    svc = _agent_service(request)
    biz = db.get(Business, current_user.business_id)
    try:
        res = svc.chat(
            db,
            business_id=current_user.business_id,
            business_name=biz.name if biz else None,
            message=payload.message,
            history=payload.history,
        )
        record_audit_event(
            db,
            business_id=current_user.business_id,
            actor_user_id=current_user.id,
            action="AGENT_CHAT",
            entity_type="agent",
            details={"tools_used": res.get("tools_used", []), "warning_count": len(res.get("warnings", []))},
        )
        db.commit()
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        # configuration / service unavailable
        msg = str(exc)
        if "not configured" in msg.lower():
            raise HTTPException(status_code=503, detail=msg) from exc
        logger.warning("Agent runtime error: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Agent service is unavailable.") from exc
    except Exception as exc:
        logger.exception("Agent chat failed")
        # Distinguish likely external service issues without leaking internals
        raise HTTPException(status_code=502, detail="The financial intelligence agent could not complete the request. Please try again.") from exc


@app.post("/api/agent/memory/sync")
def api_agent_memory_sync(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    _rate_limiter(request).check(bucket="memory_sync", key=f"biz:{current_user.business_id}", limit=10, window_seconds=60)
    svc = _memory_service(request)
    try:
        result = svc.sync_business(db, business_id=current_user.business_id)
        record_audit_event(
            db,
            business_id=current_user.business_id,
            actor_user_id=current_user.id,
            action="MEMORY_SYNC",
            entity_type="memory",
            details={"processed": result.get("processed", 0), "retained": result.get("retained", 0), "failed": result.get("failed", 0)},
        )
        db.commit()
        result["memory_status"] = svc.status(db, business_id=current_user.business_id)
        return result
    except LookupError as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail="Resource not found") from exc
    except RuntimeError as exc:
        db.rollback()
        # config issue
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        db.rollback()
        logger.exception("Memory sync failed")
        raise HTTPException(status_code=502, detail="Memory synchronization failed. Existing financial records were not modified.") from exc


@app.get("/api/agent/memory/status")
def api_agent_memory_status(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    svc = _memory_service(request)
    status_payload = svc.status(db, business_id=current_user.business_id)
    # Also expose a safe availability probe (no secrets)
    health = svc.healthcheck(business_id=current_user.business_id)
    status_payload["health"] = {k: v for k, v in health.items() if k != "detail" or not health.get("available")}
    if not health.get("available") and health.get("detail"):
        status_payload["health"]["detail"] = health["detail"]
    return status_payload

@app.get("/api/dashboard/summary")
def api_dashboard_summary(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)) -> dict:
    return dashboard_summary(db, business_id=current_user.business_id)


async def _read_import_input(
    request: Request,
    file: UploadFile | None,
    default_record_type: str | None,
) -> tuple[bytes, str | None, str | None, str | None, str | None]:
    if file is not None:
        raw = await file.read()
        return raw, file.filename, file.content_type, None, default_record_type
    ct = (request.headers.get("content-type") or "").lower()
    if "application/json" in ct:
        body_bytes = await request.body()
        try:
            parsed = json.loads(body_bytes.decode("utf-8"))
        except Exception as exc:
            raise ImportParseError("Malformed JSON request body.") from exc
        if isinstance(parsed, dict) and isinstance(parsed.get("content"), str):
            return (
                parsed["content"].encode("utf-8"),
                parsed.get("filename"),
                None,
                parsed.get("source_type"),
                parsed.get("default_record_type") or default_record_type,
            )
        return (
            body_bytes,
            "payload.json",
            "application/json",
            "json",
            default_record_type,
        )
    raise ImportParseError("Provide a CSV/JSON file upload or JSON payload.")


def _serialize_batch(b) -> dict:
    counts = {}
    errors = []
    try:
        counts = json.loads(b.counts_json) if b.counts_json else {}
    except Exception:
        counts = {}
    try:
        errors = json.loads(b.errors_json) if b.errors_json else []
    except Exception:
        errors = []
    return {
        "id": b.id,
        "business_id": b.business_id,
        "source_name": b.source_name,
        "source_type": b.source_type,
        "status": b.status,
        "started_at": b.started_at.isoformat() if b.started_at else None,
        "completed_at": b.completed_at.isoformat() if b.completed_at else None,
        "counts": counts,
        "errors": errors,
    }


@app.post("/api/imports/validate")
async def api_validate_import(
    request: Request,
    file: UploadFile | None = File(default=None),
    default_record_type: str | None = Form(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    _rate_limiter(request).check(bucket="import_validate", key=f"biz:{current_user.business_id}", limit=30, window_seconds=60)
    try:
        raw, fname, ctype, stype, drt = await _read_import_input(request, file, default_record_type)
        report = validate_import_dataset(
            db,
            business_id=current_user.business_id,
            content=raw,
            filename=fname,
            content_type=ctype,
            source_type=stype,
            default_record_type=drt,
        )
        return report.to_dict()
    except ImportParseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        logger.exception("Import validation failed")
        raise HTTPException(status_code=500, detail="Dataset validation failed.")


@app.post("/api/imports")
async def api_execute_import(
    request: Request,
    file: UploadFile | None = File(default=None),
    default_record_type: str | None = Form(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    _rate_limiter(request).check(bucket="import_execute", key=f"biz:{current_user.business_id}", limit=15, window_seconds=60)
    try:
        raw, fname, ctype, stype, drt = await _read_import_input(request, file, default_record_type)
        report = execute_import_dataset(
            db,
            business_id=current_user.business_id,
            actor_user_id=current_user.id,
            content=raw,
            filename=fname,
            content_type=ctype,
            source_type=stype,
            default_record_type=drt,
            memory_service=_memory_service(request),
        )
        return report.to_dict()
    except ImportParseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        logger.exception("Dataset import failed")
        raise HTTPException(status_code=500, detail="Dataset import failed. No records were saved.")


@app.get("/api/imports")
def api_list_imports(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[dict]:
    batches = list_ingestion_batches(db, business_id=current_user.business_id)
    return [_serialize_batch(b) for b in batches]


@app.get("/api/imports/{batch_id}")
def api_get_import(
    batch_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    try:
        b = get_ingestion_batch(db, business_id=current_user.business_id, batch_id=batch_id)
        return _serialize_batch(b)
    except TenantAccessError as exc:
        raise _tenant_error(exc) from exc


@app.get("/api/audit")
def api_list_audit(
    limit: int = 100,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[dict]:
    events = list_audit_events(db, business_id=current_user.business_id, limit=limit)
    out = []
    for e in events:
        details = None
        if e.details_json:
            try:
                details = json.loads(e.details_json)
            except Exception:
                details = None
        out.append({
            "id": e.id,
            "business_id": e.business_id,
            "actor_user_id": e.actor_user_id,
            "action": e.action,
            "entity_type": e.entity_type,
            "entity_id": e.entity_id,
            "details": details,
            "created_at": e.created_at.isoformat() if e.created_at else None,
        })
    return out
