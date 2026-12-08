from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator


CategoryType = Literal["charging", "pairing", "missing_sleep", "shipping", "exchange", "safety", "general"]
TicketStatusType = Literal[
    "open",
    "awaiting_customer",
    "pending_approval",
    "approved_sent",
    "escalated",
    "needs_manual_review",
    "resolved",
]
ReviewStatusType = Literal["ready_for_approval", "needs_manual_review", "escalated"]
ApprovalDecisionType = Literal["pending", "approved", "edited_and_approved", "rejected", "escalated"]


class IssueExtraction(BaseModel):
    category: CategoryType
    summary: str = Field(..., min_length=3, max_length=300)
    requested_outcome: str = Field(..., min_length=2, max_length=200)
    missing_info: list[str] = Field(default_factory=list)


class ExtractedContext(BaseModel):
    is_follow_up: bool = False
    linked_ticket_id: str | None = None
    quoted_history_removed: bool = False
    clean_message: str
    categories: list[CategoryType] = Field(..., min_length=1)
    primary_category: CategoryType
    issues: list[IssueExtraction] = Field(..., min_length=1)
    order_id: str | None = None
    referenced_other_order_ids: list[str] = Field(default_factory=list)
    device_model: str | None = None
    serial_number: str | None = None
    claimed_delivery_or_condition: str | None = None
    evidence_claimed_sent_before: list[str] = Field(default_factory=list)
    attachments_in_message: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    safety_risk_detected: bool = False
    safety_signals: list[str] = Field(default_factory=list)
    prompt_injection_detected: bool = False
    injection_signals: list[str] = Field(default_factory=list)


class ToolCallTrace(BaseModel):
    tool_name: Literal["get_ticket_history", "lookup_order", "search_support_policy"]
    arguments: dict[str, Any]
    status: Literal["ok", "not_found", "access_denied", "error"]
    evidence_ids: list[str] = Field(default_factory=list)
    summary: str


class CopilotDraftOutput(BaseModel):
    """Structured output validated strictly with Pydantic before any reply reaches the UI."""

    proposed_reply: str = Field(..., min_length=15, max_length=2500)
    internal_next_action: str = Field(..., min_length=10, max_length=1200)
    review_status: ReviewStatusType
    missing_evidence_requested: list[str] = Field(default_factory=list)
    cited_evidence_ids: list[str] = Field(default_factory=list)
    promised_remedies: list[str] = Field(default_factory=list)
    escalation_reason: str | None = None
    blocked_unsupported_claims: list[str] = Field(default_factory=list)
    grounding_score: float = Field(default=1.0, ge=0.0, le=1.0)
    confidence: float = Field(default=0.75, ge=0.0, le=1.0)


class InboundTicketRequest(BaseModel):
    customer_id: str = Field(..., min_length=3, max_length=64)
    subject: str = Field(..., min_length=3, max_length=240)
    message: str = Field(..., min_length=3, max_length=8000)
    attachments: list[str] = Field(default_factory=list)
    ticket_id: str | None = None
    auto_run_copilot: bool = True

    @field_validator("customer_id", "subject", "message")
    @classmethod
    def strip_whitespace(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank")
        return cleaned


class FollowUpReplyRequest(BaseModel):
    customer_id: str = Field(..., min_length=3, max_length=64)
    message: str = Field(..., min_length=2, max_length=8000)
    attachments: list[str] = Field(default_factory=list)
    auto_run_copilot: bool = True

    @field_validator("customer_id", "message")
    @classmethod
    def strip_nonempty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank")
        return cleaned


class AgentApprovalRequest(BaseModel):
    decision: Literal["approve", "edit_and_approve", "reject", "escalate"]
    agent_id: str = Field(default="agent_maya", min_length=2, max_length=64)
    edited_reply: str | None = Field(default=None, max_length=2500)
    escalation_note: str | None = Field(default=None, max_length=500)


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    message_id: str
    ticket_id: str
    sender_role: str
    sender_id: str
    raw_body: str
    clean_body: str
    attachments: list[str]
    created_at: datetime


class AuditLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    audit_id: str
    ticket_id: str
    message_id: str | None
    model_name: str
    provider: str
    prompt_injection_detected: bool
    injection_signals: list[str]
    extracted_context: dict[str, Any]
    chosen_tools: list[str]
    tool_arguments: list[dict[str, Any]]
    tool_results_summary: list[dict[str, Any]]
    evidence_ids: list[str]
    blocked_claims: list[str]
    proposed_reply: str
    internal_next_action: str
    review_status: str
    approval_decision: str
    approved_by: str | None
    final_status: str
    latency_ms: int | None = None
    grounding_score: float | None = None
    created_at: datetime
    decided_at: datetime | None


class MetricsOut(BaseModel):
    total_tickets: int
    by_status: dict[str, int]
    by_category: dict[str, int]
    total_audit_runs: int
    prompt_injections_blocked: int
    safety_escalations: int
    unsupported_claims_blocked: int
    avg_latency_ms: int | None
    avg_grounding_score: float | None


class TicketSummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    ticket_id: str
    customer_id: str
    customer_name: str | None = None
    subject: str
    status: str
    priority: str
    categories: list[str]
    known_facts: dict[str, Any]
    latest_draft: dict[str, Any] | None
    escalated_reason: str | None
    created_at: datetime
    updated_at: datetime
    message_count: int = 0


class TicketDetailOut(TicketSummaryOut):
    extracted_issues: list[dict[str, Any]]
    messages: list[MessageOut]
    audit_logs: list[AuditLogOut]


class CopilotRunResponse(BaseModel):
    ticket: TicketDetailOut
    draft: CopilotDraftOutput
    extracted_context: ExtractedContext
    tool_traces: list[ToolCallTrace]
    audit_id: str
