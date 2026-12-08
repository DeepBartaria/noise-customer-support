from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, JSON, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Customer(Base):
    __tablename__ = "copilot_customers"

    customer_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    tier: Mapped[str] = mapped_column(String(32), default="standard", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    orders: Mapped[list["Order"]] = relationship(back_populates="customer")
    tickets: Mapped[list["Ticket"]] = relationship(back_populates="customer")


class Order(Base):
    __tablename__ = "copilot_orders"

    order_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    customer_id: Mapped[str] = mapped_column(ForeignKey("copilot_customers.customer_id"), nullable=False, index=True)
    product_name: Mapped[str] = mapped_column(String(160), nullable=False)
    device_model: Mapped[str] = mapped_column(String(120), nullable=False)
    serial_number: Mapped[str] = mapped_column(String(120), nullable=False)
    color_size: Mapped[str] = mapped_column(String(80), nullable=False)
    order_status: Mapped[str] = mapped_column(String(48), nullable=False)
    ordered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    warranty_months: Mapped[int] = mapped_column(Integer, default=12, nullable=False)
    price_usd: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False)
    tracking_number: Mapped[str | None] = mapped_column(String(120), nullable=True)
    carrier: Mapped[str | None] = mapped_column(String(80), nullable=True)

    customer: Mapped["Customer"] = relationship(back_populates="orders")


class PolicyDocument(Base):
    __tablename__ = "copilot_policies"

    policy_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    category: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    required_evidence: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    escalation_triggers: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    allowed_remedies: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    return_window_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class Ticket(Base):
    __tablename__ = "copilot_tickets"

    ticket_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    customer_id: Mapped[str] = mapped_column(ForeignKey("copilot_customers.customer_id"), nullable=False, index=True)
    subject: Mapped[str] = mapped_column(String(240), nullable=False)
    status: Mapped[str] = mapped_column(String(48), default="open", nullable=False, index=True)
    priority: Mapped[str] = mapped_column(String(24), default="medium", nullable=False)
    categories: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    extracted_issues: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    known_facts: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    latest_draft: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    escalated_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    customer: Mapped["Customer"] = relationship(back_populates="tickets")
    messages: Mapped[list["TicketMessage"]] = relationship(
        back_populates="ticket", order_by="TicketMessage.created_at", cascade="all, delete-orphan"
    )
    audit_logs: Mapped[list["AuditLog"]] = relationship(
        back_populates="ticket", order_by="AuditLog.created_at.desc()", cascade="all, delete-orphan"
    )


class TicketMessage(Base):
    __tablename__ = "copilot_messages"

    message_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    ticket_id: Mapped[str] = mapped_column(ForeignKey("copilot_tickets.ticket_id"), nullable=False, index=True)
    sender_role: Mapped[str] = mapped_column(String(24), nullable=False)  # customer | agent | system
    sender_id: Mapped[str] = mapped_column(String(64), nullable=False)
    raw_body: Mapped[str] = mapped_column(Text, nullable=False)
    clean_body: Mapped[str] = mapped_column(Text, nullable=False)
    attachments: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    ticket: Mapped["Ticket"] = relationship(back_populates="messages")


class AuditLog(Base):
    __tablename__ = "copilot_audit_logs"

    audit_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    ticket_id: Mapped[str] = mapped_column(ForeignKey("copilot_tickets.ticket_id"), nullable=False, index=True)
    message_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model_name: Mapped[str] = mapped_column(String(80), nullable=False)
    provider: Mapped[str] = mapped_column(String(40), nullable=False)
    prompt_injection_detected: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    injection_signals: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    extracted_context: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    chosen_tools: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    tool_arguments: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    tool_results_summary: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    evidence_ids: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    blocked_claims: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    raw_model_output: Mapped[str] = mapped_column(Text, nullable=False)
    proposed_reply: Mapped[str] = mapped_column(Text, nullable=False)
    internal_next_action: Mapped[str] = mapped_column(Text, nullable=False)
    review_status: Mapped[str] = mapped_column(String(48), nullable=False)
    approval_decision: Mapped[str] = mapped_column(String(48), default="pending", nullable=False)
    approved_by: Mapped[str | None] = mapped_column(String(80), nullable=True)
    final_status: Mapped[str] = mapped_column(String(48), nullable=False)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    grounding_score: Mapped[float | None] = mapped_column(Numeric(4, 2), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    ticket: Mapped["Ticket"] = relationship(back_populates="audit_logs")
