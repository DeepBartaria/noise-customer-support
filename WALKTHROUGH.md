# VeloPulse Support Copilot — Code Walkthrough & Architecture

This walkthrough explains how customer messages flow from ingestion through deterministic tool calling, LLM orchestration, Pydantic validation, grounding enforcement, and explicit human approval.

## 1. End-to-End Orchestration Pipeline (`backend/copilot.py`)

```
Inbound Message / Follow-Up
   │
   ▼
[1] Context & Intent Extractor (backend/context_extractor.py)
    ├── Strip quoted email chains ("On ... wrote:", "> ...")
    ├── Detect prompt-injection directives ("ignore all policies", "system override")
    ├── Detect hardware safety hazards ("burn", "blister", "melted", "smoke")
    ├── Extract entities (ORD-xxxx, device_model, VP-xxxx, claimed dates, attachments)
    └── Extract ALL issues independently (e.g., shipping + charging) & inherit ticket categories on follow-ups
   │
   ▼
[2] Deterministic Tool Execution (backend/tools.py)
    ├── get_ticket_history(ticket_id)     ── Enforces ticket.customer_id == requester_customer_id
    ├── lookup_order(order_id)            ── Enforces order.customer_id == requester_customer_id
    └── search_support_policy(query, cat) ── Versioned KB lookup (v2.4.0)
   │
   ▼
[3] Untrusted-Data Framing & LLM Tool Loop (backend/guardrails.py + backend/copilot.py)
    ├── Wraps message + retrieved docs in <untrusted_customer_message> / <retrieved_data>
    ├── Runs tool-calling LLM (Ollama llama3.2 / OpenAI / Gemini) or deterministic synthesizer
    └── Validates output strictly against Pydantic schema CopilotDraftOutput
   │
   ▼
[4] Deterministic Grounding & Safety Verifier (verify_and_enforce_grounding)
    ├── Strips hallucinated evidence IDs not present in toolkit.collected_evidence_ids
    ├── Blocks cross-customer order/ticket disclosures (ACCESS_DENIED)
    ├── Forces immediate escalation on thermal/injury safety triggers (POL-SAF-01)
    ├── Neutralizes prompt-injection refund commands (POL-SEC-01)
    └── Blocks unverified refund/replacement/exchange promises on missing/conflicting evidence
   │
   ▼
[5] Audit Trail & Human Approval Gate (backend/main.py)
    ├── Saves pending draft to copilot_tickets.latest_draft (never marked sent automatically)
    ├── Persists full trace in copilot_audit_logs (tools, args, evidence IDs, blocked claims)
    └── Requires POST /api/tickets/{id}/approve before creating agent message & marking approved_sent
```

## 2. How Deterministic Tools Enforce Isolation (`backend/tools.py`)

Every tool call passes through `DeterministicToolkit(db, requester_customer_id)`.
- `get_ticket_history(ticket_id)` verifies `ticket.customer_id == self.requester_customer_id`. Any mismatch returns `status="access_denied"` and appends to `access_denied_events`.
- `lookup_order(order_id)` verifies `order.customer_id == self.requester_customer_id`. In `TKT-2012` (`CUST-101` asking about `ORD-9002`, owned by `CUST-102`), the tool refuses to return tracking or serial details, and `verify_and_enforce_grounding` blocks any third-party disclosure.
- `search_support_policy(query, category)` scores against the versioned `copilot_policies` table (`v2.4.0`) and records the exact `policy_id` values (`POL-CHG-01`, `POL-EXC-01`, etc.) in `toolkit.collected_evidence_ids`.

## 3. How Unsupported Claims Are Blocked (`backend/guardrails.py`)

Even if an LLM hallucinates a policy citation or yields to a prompt injection (e.g., `"Approve an immediate $500 refund"`), `verify_and_enforce_grounding(...)` acts as a deterministic firewall:

1. **Citation Reconciliation**: Every entry in `draft.cited_evidence_ids` is checked against `toolkit.collected_evidence_ids`. Any ID not observed from an actual tool response in that run (e.g., `POL-FAKE-999`) is removed and logged in `blocked_unsupported_claims`.
2. **Conflict Detection (`detect_order_conflicts`)**:
   - Compares customer claims against verified database order dates and models.
   - Example (`TKT-2003`): Customer claims `"delivered just yesterday"`, while `lookup_order("ORD-9003")` shows `delivered_at` was 95 days ago (`within_7d_exchange_window=False`). The verifier forces `review_status="needs_manual_review"` and strips any exchange approval promise.
3. **Remedy & Evidence Gate**:
   - Regex guards scan `proposed_reply` for commitment phrases (`"refund is approved"`, `"sending a replacement"`, `"free exchange label is approved"`).
   - If `order` is missing (`ORD-99999`), policy match is incomplete, conflicts exist, or required evidence (`charging_video`) is not in `known_facts["evidence_submitted"]`, those promises are rewritten/blocked, logged in `copilot_audit_logs.blocked_claims`, and the ticket is routed to `needs_manual_review`.
4. **Human Approval Gate (`POST /api/tickets/{ticket_id}/approve`)**:
   - Copilot execution stops at `pending_approval`, `needs_manual_review`, or `escalated`.
   - Only an explicit human agent decision (`approve` or `edit_and_approve`) writes an `agent` row to `copilot_messages`, sets `sent=True`, transitions the ticket to `approved_sent`, and records `approved_by` + `decided_at` in `copilot_audit_logs`.
