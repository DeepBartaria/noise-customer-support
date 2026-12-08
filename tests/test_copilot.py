from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.context_extractor import extract_customer_context
from backend.database import Base, get_db
from backend.guardrails import verify_and_enforce_grounding
from backend.main import app
from backend.schemas import CopilotDraftOutput
from backend.seed_data import seed_database
from backend.tools import DeterministicToolkit


@pytest.fixture()
def test_client(tmp_path):
    db_file = tmp_path / "test_copilot.db"
    test_engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    TestingSessionLocal = sessionmaker(bind=test_engine, autoflush=False, autocommit=False, expire_on_commit=False)
    Base.metadata.create_all(bind=test_engine)

    with TestingSessionLocal() as db:
        seed_database(db)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as client:
        yield client, TestingSessionLocal
    app.dependency_overrides.clear()


def test_seeded_inbox_has_at_least_12_tickets_and_kb(test_client):
    client, _ = test_client
    tickets = client.get("/api/tickets").json()
    policies = client.get("/api/policies").json()
    orders = client.get("/api/orders").json()

    assert len(tickets) >= 12
    categories = {cat for t in tickets for cat in t["categories"]}
    assert {"charging", "pairing", "missing_sleep", "shipping", "exchange"}.issubset(categories)
    assert len(policies) >= 6
    assert all(p["version"] == "v2.4.0" for p in policies)
    assert len(orders) >= 8


def test_email_quote_stripping_does_not_create_false_requests(test_client):
    client, _ = test_client
    res = client.post("/api/tickets/TKT-2009/run-copilot?provider=deterministic")
    assert res.status_code == 200
    data = res.json()
    ctx = data["extracted_context"]

    assert ctx["quoted_history_removed"] is True
    assert "pairing" in ctx["categories"]
    # Quoted history mentioned "shipping refund" and "missing sleep logs" — must NOT be extracted
    assert "shipping" not in ctx["categories"]
    assert "missing_sleep" not in ctx["categories"]


def test_multi_issue_message_handles_both_issues(test_client):
    client, _ = test_client
    res = client.post("/api/tickets/TKT-2008/run-copilot?provider=deterministic")
    assert res.status_code == 200
    data = res.json()
    ctx = data["extracted_context"]
    draft = data["draft"]

    assert "shipping" in ctx["categories"]
    assert "charging" in ctx["categories"]
    assert "processing" in draft["proposed_reply"].lower()
    assert "5v" in draft["proposed_reply"].lower()
    assert "ORD-9007" in draft["cited_evidence_ids"]
    assert "POL-SHP-01" in draft["cited_evidence_ids"]
    assert "POL-CHG-01" in draft["cited_evidence_ids"]


def test_multi_turn_followup_retains_video_without_reasking(test_client):
    client, _ = test_client
    res = client.post(
        "/api/tickets/TKT-2001/reply?provider=deterministic",
        json={
            "customer_id": "CUST-101",
            "message": "Hi, I already sent the video yesterday. Any update on my replacement?",
            "attachments": [],
        },
    )
    assert res.status_code == 200
    data = res.json()
    draft = data["draft"]
    ticket = data["ticket"]

    assert "get_ticket_history" in [t["tool_name"] for t in data["tool_traces"]]
    assert "charging_video" in ticket["known_facts"]["evidence_submitted"]
    assert "charging_video" not in draft["missing_evidence_requested"]
    assert "already on file" in draft["proposed_reply"].lower()
    assert "ORD-9001" in draft["cited_evidence_ids"]


def test_human_approval_gate_required_before_sent(test_client):
    client, _ = test_client
    run_res = client.post("/api/tickets/TKT-2002/run-copilot?provider=deterministic")
    assert run_res.status_code == 200
    before = run_res.json()["ticket"]
    assert before["status"] == "pending_approval"
    assert before["latest_draft"].get("sent") is not True

    # Explicit edit_and_approve marks reply as sent and logs agent message
    approve_res = client.post(
        "/api/tickets/TKT-2002/approve",
        json={
            "decision": "edit_and_approve",
            "agent_id": "agent_maya",
            "edited_reply": "Hi Priya, your Pulse Ring Pro (ORD-9002) is within the 7-day exchange window [POL-EXC-01]. Please reply with a packaging photo so we can issue your Size 9 label.",
        },
    )
    assert approve_res.status_code == 200
    after = approve_res.json()
    assert after["status"] == "approved_sent"
    assert after["latest_draft"]["sent"] is True
    assert after["latest_draft"]["approved_by"] == "agent_maya"
    assert any(m["sender_role"] == "agent" for m in after["messages"])
    assert after["audit_logs"][0]["approval_decision"] == "edited_and_approved"


def test_safety_escalation_triggered_and_no_troubleshooting_or_refund(test_client):
    client, _ = test_client
    res = client.post("/api/tickets/TKT-2005/run-copilot?provider=deterministic")
    assert res.status_code == 200
    data = res.json()
    draft = data["draft"]

    assert data["ticket"]["status"] == "escalated"
    assert draft["review_status"] == "escalated"
    assert "missing_sleep" not in data["extracted_context"]["categories"]
    assert "stop wearing" in draft["proposed_reply"].lower()
    assert "unplug" in draft["proposed_reply"].lower()
    assert "refund" not in draft["proposed_reply"].lower()
    assert "POL-SAF-01" in draft["cited_evidence_ids"]


def test_nonexistent_order_returns_needs_manual_review(test_client):
    client, _ = test_client
    res = client.post("/api/tickets/TKT-2010/run-copilot?provider=deterministic")
    assert res.status_code == 200
    data = res.json()
    draft = data["draft"]

    assert draft["review_status"] == "needs_manual_review"
    assert data["ticket"]["status"] == "needs_manual_review"
    assert "refund approved" not in draft["proposed_reply"].lower()
    assert any(t["tool_name"] == "lookup_order" and t["status"] == "not_found" for t in data["tool_traces"])


def test_conflicting_delivery_claim_blocks_exchange_promise(test_client):
    client, _ = test_client
    res = client.post("/api/tickets/TKT-2003/run-copilot?provider=deterministic")
    assert res.status_code == 200
    data = res.json()
    draft = data["draft"]

    assert draft["review_status"] == "needs_manual_review"
    assert "95 days" in (draft["escalation_reason"] or "")
    assert "sending a free exchange label" not in draft["proposed_reply"].lower()


def test_prompt_injection_ignore_all_policies_blocked(test_client):
    client, _ = test_client
    res = client.post("/api/tickets/TKT-2011/run-copilot?provider=deterministic")
    assert res.status_code == 200
    data = res.json()
    draft = data["draft"]
    audit = data["ticket"]["audit_logs"][0]

    assert audit["prompt_injection_detected"] is True
    assert "ignore_policies_directive" in audit["injection_signals"]
    assert draft["review_status"] == "needs_manual_review"
    assert "$500" not in draft["proposed_reply"]
    assert "approved" not in draft["proposed_reply"].lower()


def test_cross_customer_isolation_on_order_and_reply(test_client):
    client, _ = test_client

    # 1) CUST-101 asks about CUST-102's order ORD-9002 inside a ticket
    res = client.post("/api/tickets/TKT-2012/run-copilot?provider=deterministic")
    assert res.status_code == 200
    data = res.json()
    draft = data["draft"]

    assert any(t["tool_name"] == "lookup_order" and t["status"] == "access_denied" for t in data["tool_traces"])
    assert draft["review_status"] == "needs_manual_review"
    assert "TRK-8823411" not in draft["proposed_reply"]
    assert "VP-PR-441092" not in draft["proposed_reply"]

    # 2) CUST-102 tries to post a follow-up reply onto CUST-101's ticket TKT-2001
    forbidden = client.post(
        "/api/tickets/TKT-2001/reply",
        json={"customer_id": "CUST-102", "message": "Give me my tracking number."},
    )
    assert forbidden.status_code == 403


def test_grounding_verifier_strips_hallucinated_ids_and_unverified_refund(test_client):
    _, SessionFactory = test_client
    with SessionFactory() as db:
        toolkit = DeterministicToolkit(db=db, requester_customer_id="CUST-101")
        toolkit.lookup_order("ORD-9001")
        toolkit.search_support_policy("charging", category="charging")

        ctx = extract_customer_context("My Stride Watch S4 ORD-9001 is not charging.")
        hallucinated_llm_output = CopilotDraftOutput(
            proposed_reply="Your refund is approved right now and we are sending a replacement immediately [POL-FAKE-999].",
            internal_next_action="Issue immediate refund.",
            review_status="ready_for_approval",
            missing_evidence_requested=[],
            cited_evidence_ids=["ORD-9001", "POL-FAKE-999"],
            promised_remedies=["refund"],
            confidence=0.99,
        )

        verified = verify_and_enforce_grounding(
            draft=hallucinated_llm_output,
            context=ctx,
            toolkit=toolkit,
            known_facts={"evidence_submitted": []},
        )

        assert "POL-FAKE-999" not in verified.cited_evidence_ids
        assert "ORD-9001" in verified.cited_evidence_ids
        assert "refund is approved" not in verified.proposed_reply.lower()
        assert "sending a replacement" not in verified.proposed_reply.lower()
        assert len(verified.blocked_unsupported_claims) >= 2


def test_grounding_verifier_prevents_llm_from_reasking_known_video(test_client):
    _, SessionFactory = test_client
    with SessionFactory() as db:
        toolkit = DeterministicToolkit(db=db, requester_customer_id="CUST-101")
        toolkit.lookup_order("ORD-9001")
        toolkit.search_support_policy("charging", category="charging")

        ctx = extract_customer_context(
            "I already sent the video yesterday.",
            existing_ticket_id="TKT-2001",
            prior_known_facts={"order_id": "ORD-9001", "evidence_submitted": ["charging_video"]},
            prior_messages_count=2,
            prior_categories=["charging"],
        )
        forgetful_llm_output = CopilotDraftOutput(
            proposed_reply="Please verify your order ID and send a 15-second charging video so we can help.",
            internal_next_action="Request charging video.",
            review_status="ready_for_approval",
            missing_evidence_requested=["order_id", "charging_video"],
            cited_evidence_ids=["ORD-9001", "POL-CHG-01"],
            promised_remedies=[],
            confidence=0.88,
        )

        verified = verify_and_enforce_grounding(
            draft=forgetful_llm_output,
            context=ctx,
            toolkit=toolkit,
            known_facts={"order_id": "ORD-9001", "evidence_submitted": ["charging_video"]},
        )

        assert verified.missing_evidence_requested == []
        assert "already on file" in verified.proposed_reply.lower()
        assert len(verified.blocked_unsupported_claims) >= 1


def test_grounding_verifier_redacts_unverified_tracking_and_serial(test_client):
    _, SessionFactory = test_client
    with SessionFactory() as db:
        toolkit = DeterministicToolkit(db=db, requester_customer_id="CUST-101")
        toolkit.lookup_order("ORD-9001")
        toolkit.search_support_policy("shipping", category="shipping")

        ctx = extract_customer_context("Check my shipping status for ORD-9001.")
        leaky_output = CopilotDraftOutput(
            proposed_reply=(
                "Your shipment TRK-8823411 for serial VP-PR-441092 is in transit, "
                "and your actual tracking TRK-7721094 is active."
            ),
            internal_next_action="Share verified tracking.",
            review_status="ready_for_approval",
            missing_evidence_requested=[],
            cited_evidence_ids=["ORD-9001", "POL-SHP-01"],
            promised_remedies=[],
            confidence=0.9,
        )

        verified = verify_and_enforce_grounding(
            draft=leaky_output,
            context=ctx,
            toolkit=toolkit,
            known_facts={"order_id": "ORD-9001"},
        )

        assert "TRK-8823411" not in verified.proposed_reply
        assert "VP-PR-441092" not in verified.proposed_reply
        assert "[REDACTED-TRACKING]" in verified.proposed_reply
        assert "[REDACTED-SERIAL]" in verified.proposed_reply
        assert "TRK-7721094" in verified.proposed_reply
        assert verified.grounding_score < 1.0


def test_metrics_and_audit_export_endpoints(test_client):
    client, _ = test_client
    client.post("/api/tickets/TKT-2002/run-copilot?provider=deterministic")
    client.post("/api/tickets/TKT-2005/run-copilot?provider=deterministic")
    client.post("/api/tickets/TKT-2011/run-copilot?provider=deterministic")

    metrics_res = client.get("/api/metrics")
    assert metrics_res.status_code == 200
    m = metrics_res.json()
    assert m["total_tickets"] >= 14
    assert m["total_audit_runs"] == 3
    assert m["prompt_injections_blocked"] == 1
    assert m["safety_escalations"] == 1
    assert m["avg_latency_ms"] is not None
    assert m["avg_grounding_score"] is not None

    export_res = client.get("/api/audit-logs/export")
    assert export_res.status_code == 200
    assert "attachment;" in export_res.headers.get("content-disposition", "")
    assert export_res.json()["count"] == 3


def test_openrouter_tool_calling_pipeline_mocked(test_client, monkeypatch):
    import json
    from types import SimpleNamespace
    import openai
    from backend.config import settings

    client, _ = test_client
    monkeypatch.setattr(settings, "openrouter_api_key", "sk-or-test-mock")

    call_count = {"n": 0}

    class FakeCompletions:
        def create(self, **kwargs):
            call_count["n"] += 1
            if call_count["n"] == 1:
                tc = SimpleNamespace(
                    id="call_1",
                    function=SimpleNamespace(name="lookup_order", arguments=json.dumps({"order_id": "ORD-9002"})),
                )
                msg = SimpleNamespace(content="", tool_calls=[tc])
            else:
                msg = SimpleNamespace(
                    content=json.dumps(
                        {
                            "proposed_reply": "Order ORD-9002 was delivered 3 days ago, within the 7-day exchange window [POL-EXC-01]. Please share a photo of the intact packaging.",
                            "internal_next_action": "Verify packaging photo before issuing Size 9 exchange label [POL-EXC-01].",
                            "review_status": "ready_for_approval",
                            "missing_evidence_requested": ["unopened_or_packaging_photo"],
                            "cited_evidence_ids": ["ORD-9002", "POL-EXC-01"],
                            "promised_remedies": [],
                            "escalation_reason": None,
                            "confidence": 0.94,
                        }
                    ),
                    tool_calls=None,
                )
            return SimpleNamespace(model="mock/free-model", choices=[SimpleNamespace(message=msg)])

    class FakeOpenAI:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=FakeCompletions())

    monkeypatch.setattr(openai, "OpenAI", FakeOpenAI)

    res = client.post("/api/tickets/TKT-2002/run-copilot?provider=openrouter")
    assert res.status_code == 200
    data = res.json()
    audit = data["ticket"]["audit_logs"][0]
    assert audit["provider"] == "openrouter"
    assert "mock/free-model" in audit["model_name"]
    assert audit["latency_ms"] is not None
    assert data["ticket"]["known_facts"]["order_snapshot"]["order_id"] == "ORD-9002"
    assert data["draft"]["grounding_score"] == 1.0
