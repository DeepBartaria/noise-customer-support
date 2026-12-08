# VeloPulse Support Atelier — Wearable Device Support Copilot

An LLM-powered support copilot for a wearable-device brand (**VeloPulse Wearables**), built with **Python + FastAPI**, **Pydantic v2**, **SQLAlchemy (PostgreSQL)**, and a **stylish maximalism HTML/CSS/JS** human-in-the-loop inbox.

## Features Implemented

- **Support Inbox & Simulated Dataset (`backend/seed_data.py`)**:
  - 14 simulated tickets across `charging`, `pairing`, `missing_sleep`, `shipping`, `exchange`, and `safety` — including multi-issue messages, quoted email threads, multi-turn follow-ups, nonexistent orders, conflicting delivery claims, prompt injection, and cross-customer snooping.
  - 8 customers, 8 wearable orders (`Stride Watch S4`, `Pulse Ring Pro`, `Lumina Band Air`, `SleepCore Halo`), and 8 versioned support policies (`v2.4.0`).
- **Context & Intent Extraction (`backend/context_extractor.py`)**:
  - Strips quoted email chains (`On ... wrote:`, `> ...`, `-----Original Message-----`) before intent parsing.
  - Extracts multiple issues in a single message without dropping any.
  - Detects safety risks and prompt-injection directives, and avoids re-asking for evidence already saved in `known_facts` / prior attachments.
- **Deterministic Tool Calling & Retrieval (`backend/tools.py`)**:
  - `get_ticket_history(ticket_id)`
  - `lookup_order(order_id)`
  - `search_support_policy(query, category)`
  - Customer-scoped isolation (`requester_customer_id`) blocks cross-customer ticket/order access.
- **Grounding Verifier & Human Approval Gate (`backend/guardrails.py`, `backend/main.py`)**:
  - Strict Pydantic validation (`CopilotDraftOutput`), untrusted-input delimiters, citation verification, conflict detection, and blocking of unsupported refund/replacement promises.
  - Explicit human approval (`approve`, `edit_and_approve`, `reject`, `escalate`) required before any reply is marked `approved_sent`.
  - Complete audit trail stored in `copilot_audit_logs`.
- **Stylish Maximalism Web Inbox (`frontend/`)**:
  - Pure HTML, CSS, and vanilla JS featuring a 3-column Velvet & Brass Atelier workbench for inspecting threads, simulating follow-ups, reviewing tool traces/evidence IDs, and approving or escalating drafts.

## Database Configuration

Six tables are created via SQLAlchemy (`copilot_customers`, `copilot_orders`, `copilot_policies`, `copilot_tickets`, `copilot_messages`, `copilot_audit_logs`).

> **Note on the provided Supabase URI:** Testing `aws-0-ap-southeast-1.pooler.supabase.com` and `aws-1-ap-southeast-1.pooler.supabase.com` returned `FATAL: (ENOTFOUND) tenant/user postgres.ggpgbxwthxwedsdynuee not found` (the remote Supabase project appears paused/deleted). The `.env` is configured for local PostgreSQL (`postgresql://localhost:5432/noise_copilot`), and `backend/config.py` automatically normalizes Prisma-style query params (`connection_limit`, `pool_timeout`) so you can swap back to any active PostgreSQL/Supabase `DATABASE_URL` in `.env` and run `python scripts/init_db.py`.

## Setup & Run Instructions

```bash
# 1. Create virtual environment & install dependencies
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 2. Configure environment
cp .env.example .env
# Ensure PostgreSQL is running (e.g., `createdb noise_copilot`)

# 3. Initialize database tables and seed simulated data
python scripts/init_db.py

# 4. Start the FastAPI server + HTML/CSS frontend
uvicorn backend.main:app --reload --port 8000
```

Open `http://127.0.0.1:8000` in your browser (API docs at `http://127.0.0.1:8000/docs`).

## Running Automated Tests

```bash
pytest -v
```

The test suite (`tests/test_copilot.py`) covers 11 core scenarios: seeded inbox coverage, quoted email stripping, dual-issue handling, multi-turn follow-up context retention, explicit human approval gate, safety escalation, nonexistent order handling, conflicting delivery-claim blocking, prompt-injection containment, cross-customer isolation, and grounding verification of hallucinated citations.

## Code Walkthrough & Demo Video

- See [WALKTHROUGH.md](WALKTHROUGH.md) for a detailed explanation of tool orchestration and unsupported-claim blocking.
- See `demo_walkthrough.mp4` for a short walkthrough covering a new ticket, multi-turn follow-up, human approval, and safety escalation.
