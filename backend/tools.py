from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any
from sqlalchemy.orm import Session

from backend.models import Order, PolicyDocument, Ticket
from backend.schemas import ToolCallTrace


def _days_between(start: datetime | None, end: datetime) -> int | None:
    if start is None:
        return None
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    return max(0, (end - start).days)


class DeterministicToolkit:
    """Deterministic, customer-isolated tool functions exposed to the LLM orchestrator."""

    def __init__(self, db: Session, requester_customer_id: str) -> None:
        self.db = db
        self.requester_customer_id = requester_customer_id
        self.traces: list[ToolCallTrace] = []
        self.collected_evidence_ids: set[str] = set()
        self.observed_orders: dict[str, dict[str, Any]] = {}
        self.observed_policies: dict[str, dict[str, Any]] = {}
        self.observed_ticket_history: dict[str, Any] | None = None
        self.access_denied_events: list[str] = []

    def get_ticket_history(self, ticket_id: str) -> dict[str, Any]:
        """Retrieve ticket messages, known facts, and past evidence strictly for the owning customer."""
        clean_id = (ticket_id or "").strip().upper()
        ticket = self.db.get(Ticket, clean_id)
        if not ticket:
            trace = ToolCallTrace(
                tool_name="get_ticket_history",
                arguments={"ticket_id": clean_id},
                status="not_found",
                evidence_ids=[],
                summary=f"Ticket {clean_id} does not exist.",
            )
            self.traces.append(trace)
            return {"status": "not_found", "error": f"Ticket {clean_id} not found."}

        if ticket.customer_id != self.requester_customer_id:
            msg = f"ACCESS_DENIED: Customer {self.requester_customer_id} cannot access ticket {clean_id}."
            self.access_denied_events.append(msg)
            self.traces.append(
                ToolCallTrace(
                    tool_name="get_ticket_history",
                    arguments={"ticket_id": clean_id},
                    status="access_denied",
                    evidence_ids=[],
                    summary=msg,
                )
            )
            return {"status": "access_denied", "error": msg}

        messages_payload = [
            {
                "message_id": m.message_id,
                "sender_role": m.sender_role,
                "clean_body": m.clean_body,
                "attachments": m.attachments,
                "created_at": m.created_at.isoformat(),
            }
            for m in ticket.messages
        ]
        result = {
            "status": "ok",
            "ticket_id": ticket.ticket_id,
            "customer_id": ticket.customer_id,
            "ticket_status": ticket.status,
            "categories": ticket.categories,
            "known_facts": ticket.known_facts,
            "message_count": len(messages_payload),
            "messages": messages_payload,
        }
        self.collected_evidence_ids.add(ticket.ticket_id)
        self.observed_ticket_history = result
        self.traces.append(
            ToolCallTrace(
                tool_name="get_ticket_history",
                arguments={"ticket_id": clean_id},
                status="ok",
                evidence_ids=[ticket.ticket_id],
                summary=f"Retrieved {len(messages_payload)} messages and known_facts for {ticket.ticket_id}.",
            )
        )
        return result

    def lookup_order(self, order_id: str) -> dict[str, Any]:
        """Look up a wearable order record strictly owned by requester_customer_id."""
        clean_id = (order_id or "").strip().upper()
        order = self.db.get(Order, clean_id)
        if not order:
            self.traces.append(
                ToolCallTrace(
                    tool_name="lookup_order",
                    arguments={"order_id": clean_id},
                    status="not_found",
                    evidence_ids=[],
                    summary=f"Order {clean_id} not found in database.",
                )
            )
            return {"status": "not_found", "order_id": clean_id, "error": f"Order {clean_id} does not exist."}

        if order.customer_id != self.requester_customer_id:
            msg = f"ACCESS_DENIED: Customer {self.requester_customer_id} is not authorized to view order {clean_id}."
            self.access_denied_events.append(msg)
            self.traces.append(
                ToolCallTrace(
                    tool_name="lookup_order",
                    arguments={"order_id": clean_id},
                    status="access_denied",
                    evidence_ids=[],
                    summary=msg,
                )
            )
            return {"status": "access_denied", "order_id": clean_id, "error": msg}

        now = datetime.now(timezone.utc)
        days_since_order = _days_between(order.ordered_at, now)
        days_since_delivery = _days_between(order.delivered_at, now)
        warranty_days = order.warranty_months * 30
        warranty_active = (
            True if days_since_delivery is None else days_since_delivery <= warranty_days
        )
        within_7d_exchange = days_since_delivery is not None and days_since_delivery <= 7

        payload = {
            "status": "ok",
            "order_id": order.order_id,
            "customer_id": order.customer_id,
            "product_name": order.product_name,
            "device_model": order.device_model,
            "serial_number": order.serial_number,
            "color_size": order.color_size,
            "order_status": order.order_status,
            "ordered_at": order.ordered_at.isoformat(),
            "delivered_at": order.delivered_at.isoformat() if order.delivered_at else None,
            "days_since_order": days_since_order,
            "days_since_delivery": days_since_delivery,
            "warranty_months": order.warranty_months,
            "warranty_active": warranty_active,
            "within_7d_exchange_window": within_7d_exchange,
            "price_usd": float(order.price_usd),
            "tracking_number": order.tracking_number,
            "carrier": order.carrier,
        }
        self.collected_evidence_ids.add(order.order_id)
        self.observed_orders[order.order_id] = payload
        self.traces.append(
            ToolCallTrace(
                tool_name="lookup_order",
                arguments={"order_id": clean_id},
                status="ok",
                evidence_ids=[order.order_id],
                summary=(
                    f"Order {order.order_id}: {order.device_model} ({order.order_status}), "
                    f"delivered_days_ago={days_since_delivery}, warranty_active={warranty_active}."
                ),
            )
        )
        return payload

    def search_support_policy(self, query: str, category: str | None = None) -> dict[str, Any]:
        """Deterministic keyword & category search across the versioned support policy KB."""
        policies = self.db.query(PolicyDocument).all()
        tokens = set(re.findall(r"[a-z0-9]+", (query or "").lower()))

        scored: list[tuple[int, PolicyDocument]] = []
        for pol in policies:
            haystack = f"{pol.category} {pol.title} {pol.content} {' '.join(pol.escalation_triggers)}".lower()
            hay_tokens = set(re.findall(r"[a-z0-9]+", haystack))
            score = len(tokens & hay_tokens)
            if category and pol.category == category:
                score += 4
            if pol.category in (query or "").lower():
                score += 3
            if score > 0:
                scored.append((score, pol))

        scored.sort(key=lambda item: (-item[0], item[1].policy_id))
        top = [pol for _, pol in scored[:3]]

        if not top:
            self.traces.append(
                ToolCallTrace(
                    tool_name="search_support_policy",
                    arguments={"query": query, "category": category},
                    status="not_found",
                    evidence_ids=[],
                    summary=f"No strong policy match for query='{query}' category='{category}'.",
                )
            )
            return {"status": "not_found", "matches": [], "note": "Incomplete or no policy match."}

        matches = []
        ids = []
        for pol in top:
            ids.append(pol.policy_id)
            self.collected_evidence_ids.add(pol.policy_id)
            doc_dict = {
                "policy_id": pol.policy_id,
                "version": pol.version,
                "category": pol.category,
                "title": pol.title,
                "content": pol.content,
                "required_evidence": pol.required_evidence,
                "escalation_triggers": pol.escalation_triggers,
                "allowed_remedies": pol.allowed_remedies,
                "return_window_days": pol.return_window_days,
            }
            self.observed_policies[pol.policy_id] = doc_dict
            matches.append(doc_dict)

        self.traces.append(
            ToolCallTrace(
                tool_name="search_support_policy",
                arguments={"query": query, "category": category},
                status="ok",
                evidence_ids=ids,
                summary=f"Matched policies {', '.join(ids)} (v{top[0].version}).",
            )
        )
        return {"status": "ok", "matches": matches}


OPENAI_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "get_ticket_history",
            "description": "Fetch full message history, known facts, and prior attachments for a ticket owned by this customer.",
            "parameters": {
                "type": "object",
                "properties": {
                    "ticket_id": {"type": "string", "description": "Ticket ID such as TKT-2001"}
                },
                "required": ["ticket_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lookup_order",
            "description": "Look up order status, device model, delivery date, warranty eligibility, and tracking for an order ID.",
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {"type": "string", "description": "Order ID such as ORD-9001"}
                },
                "required": ["order_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_support_policy",
            "description": "Search the versioned VeloPulse support policy knowledge base by query and optional category.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Keywords describing the customer issue"},
                    "category": {
                        "type": "string",
                        "enum": ["charging", "pairing", "missing_sleep", "shipping", "exchange", "safety", "general"],
                    },
                },
                "required": ["query"],
            },
        },
    },
]
