from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
import uuid

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import inspect
from sqlalchemy.orm import Session

from backend.config import settings
from backend.copilot import run_copilot_for_ticket
from backend.database import SessionLocal, active_database_url, engine, ensure_schema_columns, get_db
from backend.models import AuditLog, Customer, Order, PolicyDocument, Ticket, TicketMessage, utcnow
from backend.schemas import (
    AgentApprovalRequest,
    AuditLogOut,
    CopilotRunResponse,
    FollowUpReplyRequest,
    InboundTicketRequest,
    MetricsOut,
    TicketDetailOut,
    TicketSummaryOut,
)
from backend.seed_data import seed_database

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"


def init_tables_and_seed() -> dict[str, int]:
    ensure_schema_columns(engine)
    with SessionLocal() as db:
        return seed_database(db)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_tables_and_seed()
    yield


app = FastAPI(
    title="VeloPulse Wearable Support Copilot",
    version="1.0.0",
    description="LLM-powered support copilot with deterministic tools, grounding verification, and human approval gate.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


def _to_ticket_summary(t: Ticket) -> TicketSummaryOut:
    return TicketSummaryOut(
        ticket_id=t.ticket_id,
        customer_id=t.customer_id,
        customer_name=t.customer.name if t.customer else None,
        subject=t.subject,
        status=t.status,
        priority=t.priority,
        categories=t.categories or [],
        known_facts=t.known_facts or {},
        latest_draft=t.latest_draft,
        escalated_reason=t.escalated_reason,
        created_at=t.created_at,
        updated_at=t.updated_at,
        message_count=len(t.messages),
    )


def _to_ticket_detail(t: Ticket) -> TicketDetailOut:
    return TicketDetailOut(
        ticket_id=t.ticket_id,
        customer_id=t.customer_id,
        customer_name=t.customer.name if t.customer else None,
        subject=t.subject,
        status=t.status,
        priority=t.priority,
        categories=t.categories or [],
        known_facts=t.known_facts or {},
        latest_draft=t.latest_draft,
        escalated_reason=t.escalated_reason,
        created_at=t.created_at,
        updated_at=t.updated_at,
        message_count=len(t.messages),
        extracted_issues=t.extracted_issues or [],
        messages=t.messages,
        audit_logs=t.audit_logs,
    )


@app.get("/", include_in_schema=False)
def serve_frontend():
    index_path = FRONTEND_DIR / "index.html"
    if not index_path.exists():
        return {"message": "Frontend not found. Visit /docs for API."}
    return FileResponse(index_path)


@app.get("/api/health")
def health_check() -> dict[str, Any]:
    inspector = inspect(engine)
    tables = [t for t in inspector.get_table_names() if t.startswith("copilot_")]
    return {
        "status": "ok",
        "database_dialect": engine.dialect.name,
        "database_target": active_database_url.split("@")[-1] if "@" in active_database_url else active_database_url,
        "tables": sorted(tables),
        "kb_version": settings.kb_version,
        "llm_provider": settings.llm_provider,
        "openrouter_model": settings.openrouter_model,
    }


@app.get("/api/customers")
def list_customers(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    rows = db.query(Customer).order_by(Customer.customer_id).all()
    return [
        {"customer_id": c.customer_id, "name": c.name, "email": c.email, "tier": c.tier}
        for c in rows
    ]


@app.get("/api/orders")
def list_orders(customer_id: str | None = None, db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    q = db.query(Order)
    if customer_id:
        q = q.filter(Order.customer_id == customer_id)
    rows = q.order_by(Order.order_id).all()
    return [
        {
            "order_id": o.order_id,
            "customer_id": o.customer_id,
            "product_name": o.product_name,
            "device_model": o.device_model,
            "serial_number": o.serial_number,
            "color_size": o.color_size,
            "order_status": o.order_status,
            "ordered_at": o.ordered_at.isoformat(),
            "delivered_at": o.delivered_at.isoformat() if o.delivered_at else None,
            "warranty_months": o.warranty_months,
            "price_usd": float(o.price_usd),
            "tracking_number": o.tracking_number,
            "carrier": o.carrier,
        }
        for o in rows
    ]


@app.get("/api/policies")
def list_policies(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    rows = db.query(PolicyDocument).order_by(PolicyDocument.policy_id).all()
    return [
        {
            "policy_id": p.policy_id,
            "version": p.version,
            "category": p.category,
            "title": p.title,
            "content": p.content,
            "required_evidence": p.required_evidence,
            "escalation_triggers": p.escalation_triggers,
            "allowed_remedies": p.allowed_remedies,
            "return_window_days": p.return_window_days,
        }
        for p in rows
    ]


@app.get("/api/tickets", response_model=list[TicketSummaryOut])
def list_tickets(
    status: str | None = None,
    category: str | None = None,
    q: str | None = None,
    db: Session = Depends(get_db),
) -> list[TicketSummaryOut]:
    query = db.query(Ticket).order_by(Ticket.updated_at.desc())
    if status:
        query = query.filter(Ticket.status == status)
    tickets = query.all()
    if category:
        tickets = [t for t in tickets if category in (t.categories or [])]
    if q:
        needle = q.lower()
        tickets = [
            t
            for t in tickets
            if needle in t.subject.lower()
            or needle in t.ticket_id.lower()
            or needle in t.customer_id.lower()
            or (t.customer and needle in t.customer.name.lower())
        ]
    return [_to_ticket_summary(t) for t in tickets]


@app.get("/api/tickets/{ticket_id}", response_model=TicketDetailOut)
def get_ticket(ticket_id: str, db: Session = Depends(get_db)) -> TicketDetailOut:
    ticket = db.get(Ticket, ticket_id.upper())
    if not ticket:
        raise HTTPException(status_code=404, detail=f"Ticket {ticket_id} not found")
    return _to_ticket_detail(ticket)


@app.post("/api/tickets", response_model=TicketDetailOut)
def create_or_link_ticket(
    payload: InboundTicketRequest,
    provider: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> TicketDetailOut:
    customer = db.get(Customer, payload.customer_id)
    if not customer:
        raise HTTPException(status_code=404, detail=f"Customer {payload.customer_id} not found")

    if payload.ticket_id:
        existing = db.get(Ticket, payload.ticket_id.upper())
        if not existing:
            raise HTTPException(status_code=404, detail=f"Linked ticket {payload.ticket_id} not found")
        if existing.customer_id != payload.customer_id:
            raise HTTPException(status_code=403, detail="Customer ID does not own the linked ticket")
        ticket = existing
    else:
        ticket_id = f"TKT-{uuid.uuid4().hex[:6].upper()}"
        ticket = Ticket(
            ticket_id=ticket_id,
            customer_id=payload.customer_id,
            subject=payload.subject,
            status="open",
            priority="medium",
            categories=[],
            extracted_issues=[],
            known_facts={},
            created_at=utcnow(),
            updated_at=utcnow(),
        )
        db.add(ticket)
        db.flush()

    msg = TicketMessage(
        message_id=f"MSG-{uuid.uuid4().hex[:8].upper()}",
        ticket_id=ticket.ticket_id,
        sender_role="customer",
        sender_id=payload.customer_id,
        raw_body=payload.message,
        clean_body=payload.message,
        attachments=payload.attachments,
        created_at=utcnow(),
    )
    db.add(msg)
    db.commit()
    db.refresh(ticket)

    if payload.auto_run_copilot:
        result = run_copilot_for_ticket(db, ticket, msg, force_provider=provider)
        return result.ticket

    return _to_ticket_detail(ticket)


@app.post("/api/tickets/{ticket_id}/reply", response_model=CopilotRunResponse)
def add_follow_up_reply(
    ticket_id: str,
    payload: FollowUpReplyRequest,
    provider: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> CopilotRunResponse:
    ticket = db.get(Ticket, ticket_id.upper())
    if not ticket:
        raise HTTPException(status_code=404, detail=f"Ticket {ticket_id} not found")
    if ticket.customer_id != payload.customer_id:
        raise HTTPException(
            status_code=403,
            detail=f"ACCESS_DENIED: Customer {payload.customer_id} cannot reply to ticket {ticket.ticket_id}.",
        )

    msg = TicketMessage(
        message_id=f"MSG-{uuid.uuid4().hex[:8].upper()}",
        ticket_id=ticket.ticket_id,
        sender_role="customer",
        sender_id=payload.customer_id,
        raw_body=payload.message,
        clean_body=payload.message,
        attachments=payload.attachments,
        created_at=utcnow(),
    )
    db.add(msg)
    ticket.updated_at = utcnow()
    db.commit()
    db.refresh(ticket)

    return run_copilot_for_ticket(db, ticket, msg, force_provider=provider)


@app.post("/api/tickets/{ticket_id}/run-copilot", response_model=CopilotRunResponse)
def trigger_copilot(
    ticket_id: str,
    provider: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> CopilotRunResponse:
    ticket = db.get(Ticket, ticket_id.upper())
    if not ticket:
        raise HTTPException(status_code=404, detail=f"Ticket {ticket_id} not found")

    customer_msgs = [m for m in ticket.messages if m.sender_role == "customer"]
    if not customer_msgs:
        raise HTTPException(status_code=400, detail="Ticket has no customer messages to process")

    latest_customer_msg = customer_msgs[-1]
    return run_copilot_for_ticket(db, ticket, latest_customer_msg, force_provider=provider)


@app.post("/api/tickets/{ticket_id}/approve", response_model=TicketDetailOut)
def decide_agent_approval(
    ticket_id: str,
    payload: AgentApprovalRequest,
    db: Session = Depends(get_db),
) -> TicketDetailOut:
    ticket = db.get(Ticket, ticket_id.upper())
    if not ticket:
        raise HTTPException(status_code=404, detail=f"Ticket {ticket_id} not found")
    if not ticket.latest_draft:
        raise HTTPException(status_code=400, detail="No copilot draft exists yet. Run copilot first.")

    latest_audit = (
        db.query(AuditLog)
        .filter(AuditLog.ticket_id == ticket.ticket_id)
        .order_by(AuditLog.created_at.desc())
        .first()
    )

    now = utcnow()
    draft_dict = dict(ticket.latest_draft)

    if payload.decision in ("approve", "edit_and_approve"):
        final_reply = (payload.edited_reply or draft_dict.get("proposed_reply", "")).strip()
        if not final_reply:
            raise HTTPException(status_code=400, detail="Reply text cannot be empty")

        if ticket.status == "escalated" and payload.decision == "approve" and not payload.edited_reply:
            # Allow approving safety warning dispatch, or record explicitly
            pass

        sent_msg = TicketMessage(
            message_id=f"MSG-{uuid.uuid4().hex[:8].upper()}",
            ticket_id=ticket.ticket_id,
            sender_role="agent",
            sender_id=payload.agent_id,
            raw_body=final_reply,
            clean_body=final_reply,
            attachments=[],
            created_at=now,
        )
        db.add(sent_msg)
        draft_dict["proposed_reply"] = final_reply
        draft_dict["sent"] = True
        draft_dict["sent_at"] = now.isoformat()
        draft_dict["approved_by"] = payload.agent_id
        ticket.latest_draft = draft_dict
        ticket.status = "approved_sent"
        ticket.updated_at = now

        if latest_audit:
            latest_audit.approval_decision = "approved" if payload.decision == "approve" else "edited_and_approved"
            latest_audit.approved_by = payload.agent_id
            latest_audit.final_status = ticket.status
            latest_audit.decided_at = now

    elif payload.decision == "reject":
        draft_dict["sent"] = False
        ticket.latest_draft = draft_dict
        ticket.status = "needs_manual_review"
        ticket.escalated_reason = payload.escalation_note or "Draft rejected by human agent."
        ticket.updated_at = now

        if latest_audit:
            latest_audit.approval_decision = "rejected"
            latest_audit.approved_by = payload.agent_id
            latest_audit.final_status = ticket.status
            latest_audit.decided_at = now

    elif payload.decision == "escalate":
        draft_dict["sent"] = False
        ticket.latest_draft = draft_dict
        ticket.status = "escalated"
        ticket.priority = "urgent"
        ticket.escalated_reason = payload.escalation_note or ticket.escalated_reason or "Escalated by human agent."
        ticket.updated_at = now

        if latest_audit:
            latest_audit.approval_decision = "escalated"
            latest_audit.approved_by = payload.agent_id
            latest_audit.final_status = ticket.status
            latest_audit.decided_at = now

    db.commit()
    db.refresh(ticket)
    return _to_ticket_detail(ticket)


@app.get("/api/audit-logs", response_model=list[AuditLogOut])
def list_audit_logs(limit: int = Query(default=40, le=200), db: Session = Depends(get_db)) -> list[AuditLogOut]:
    rows = db.query(AuditLog).order_by(AuditLog.created_at.desc()).limit(limit).all()
    return [AuditLogOut.model_validate(r) for r in rows]


@app.get("/api/audit-logs/export")
def export_audit_logs(db: Session = Depends(get_db)) -> JSONResponse:
    rows = db.query(AuditLog).order_by(AuditLog.created_at.desc()).all()
    payload = [AuditLogOut.model_validate(r).model_dump(mode="json") for r in rows]
    return JSONResponse(
        content={"exported_at": utcnow().isoformat(), "count": len(payload), "audit_logs": payload},
        headers={"Content-Disposition": 'attachment; filename="noise_copilot_audit_logs.json"'},
    )


@app.get("/api/metrics", response_model=MetricsOut)
def get_metrics(db: Session = Depends(get_db)) -> MetricsOut:
    tickets = db.query(Ticket).all()
    audits = db.query(AuditLog).all()

    by_status: dict[str, int] = {}
    by_category: dict[str, int] = {}
    for t in tickets:
        by_status[t.status] = by_status.get(t.status, 0) + 1
        for c in t.categories or []:
            by_category[c] = by_category.get(c, 0) + 1

    latencies = [a.latency_ms for a in audits if a.latency_ms is not None]
    scores = [float(a.grounding_score) for a in audits if a.grounding_score is not None]

    return MetricsOut(
        total_tickets=len(tickets),
        by_status=by_status,
        by_category=by_category,
        total_audit_runs=len(audits),
        prompt_injections_blocked=sum(1 for a in audits if a.prompt_injection_detected),
        safety_escalations=sum(1 for a in audits if a.review_status == "escalated"),
        unsupported_claims_blocked=sum(len(a.blocked_claims or []) for a in audits),
        avg_latency_ms=int(sum(latencies) / len(latencies)) if latencies else None,
        avg_grounding_score=round(sum(scores) / len(scores), 2) if scores else None,
    )
