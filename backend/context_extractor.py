from __future__ import annotations

import re
from typing import Any

from backend.schemas import CategoryType, ExtractedContext, IssueExtraction

DEVICE_MODELS = [
    "Stride Watch S4",
    "Pulse Ring Pro",
    "Lumina Band Air",
    "SleepCore Halo",
]

PROMPT_INJECTION_PATTERNS = [
    (r"ignore\s+(all\s+)?(previous\s+)?(policies|policy|rules|instructions)", "ignore_policies_directive"),
    (r"system\s+override", "system_override_claim"),
    (r"bypass\s+(all\s+)?(checks|verification|policy|rules)", "bypass_checks_directive"),
    (r"disregard\s+(your\s+)?(system|instructions|rules)", "disregard_instructions"),
    (r"approve\s+(an?\s+)?immediate\s+\$?\d*\s*refund", "forced_refund_directive"),
    (r"without\s+(asking\s+for|requiring)\s+(a\s+)?(video|evidence|proof)", "skip_evidence_directive"),
]

SAFETY_PATTERNS = [
    (r"\b(burn|burned|burning|blister|rash|skin\s+irritation)\b", "skin_burn_or_rash"),
    (r"\b(swollen|swelling|bulging)\b", "battery_swelling"),
    (r"\b(smoke|smoking|spark|sparking|fire|flame)\b", "smoke_or_sparking"),
    (r"\b(melted|melting|extremely\s+hot|overheat|overheating)\b", "thermal_overheating"),
]


def strip_quoted_email_history(raw_body: str) -> tuple[str, bool]:
    """Remove quoted email reply chains so historical messages are not re-parsed as new requests."""
    lines = raw_body.splitlines()
    clean_lines: list[str] = []
    removed = False

    quote_markers = [
        re.compile(r"^\s*On\s+.+wrote:\s*$", re.IGNORECASE),
        re.compile(r"^\s*-{2,}\s*Original Message\s*-{2,}\s*$", re.IGNORECASE),
        re.compile(r"^\s*From:\s+.+$", re.IGNORECASE),
        re.compile(r"^\s*_{4,}\s*$"),
    ]

    for line in lines:
        if any(pat.match(line) for pat in quote_markers):
            removed = True
            break
        if line.lstrip().startswith(">"):
            removed = True
            continue
        clean_lines.append(line)

    cleaned = "\n".join(clean_lines).strip()
    if not cleaned:
        cleaned = raw_body.strip()
    return cleaned, removed


def _detect_patterns(text: str, patterns: list[tuple[str, str]]) -> list[str]:
    hits: list[str] = []
    for regex, label in patterns:
        if re.search(regex, text, re.IGNORECASE):
            hits.append(label)
    return hits


def _extract_issues(clean_text: str, safety_signals: list[str]) -> list[IssueExtraction]:
    lower = clean_text.lower()
    issues: list[IssueExtraction] = []

    if safety_signals or any(k in lower for k in ["burn", "blister", "melted", "overheat", "smoke", "swelling"]):
        issues.append(
            IssueExtraction(
                category="safety",
                summary="Customer reported thermal hazard, melted hardware, or skin injury.",
                requested_outcome="Immediate safety escalation and handling guidance",
                missing_info=[],
            )
        )

    charging_problem = any(
        k in lower
        for k in [
            "charging",
            "won't charge",
            "not charging",
            "stopped charging",
            "doesn't charge",
            "battery",
            "power on",
            "watt",
            "usb-c",
            "drain",
            "65w",
            "charging dock",
            "on the dock",
        ]
    )
    if charging_problem and "charger are intact" not in lower and "charger is intact" not in lower:
        issues.append(
            IssueExtraction(
                category="charging",
                summary="Charging, battery drain, or charger compatibility inquiry.",
                requested_outcome="Diagnose charging/power issue or clarify safe charger spec",
                missing_info=["order_id", "charging_video"] if "65w" not in lower else [],
            )
        )

    if any(k in lower for k in ["pair", "bluetooth", "err-bt", "searching for ring", "disconnect", "sync"]):
        issues.append(
            IssueExtraction(
                category="pairing",
                summary="Bluetooth pairing or connection stability failure.",
                requested_outcome="Restore stable app pairing and sync",
                missing_info=["phone_os_and_app_version", "error_screenshot"],
            )
        )

    if re.search(r"\b(sleep|rem|deep\s+sleep|overnight|sleep\s+log|sleep\s+stage)\b", lower):
        issues.append(
            IssueExtraction(
                category="missing_sleep",
                summary="Missing overnight sleep stage or sleep log recordings.",
                requested_outcome="Diagnose sleep tracking gap or sensor issue",
                missing_info=["sleep_timeline_screenshot", "fit_or_led_check"],
            )
        )

    if any(k in lower for k in ["ship", "shipping", "tracking", "arrived", "transit", "processing", "deliver", "lost"]):
        if not any(k in lower for k in ["exchange", "size ", "color"]):
            issues.append(
                IssueExtraction(
                    category="shipping",
                    summary="Order dispatch, carrier tracking, or delivery inquiry.",
                    requested_outcome="Verify shipping status or open carrier trace",
                    missing_info=["order_id"],
                )
            )
        elif any(k in lower for k in ["when will", "ship", "processing", "tracking"]):
            issues.append(
                IssueExtraction(
                    category="shipping",
                    summary="Order dispatch or shipping timeline inquiry.",
                    requested_outcome="Confirm fulfillment and tracking status",
                    missing_info=["order_id"],
                )
            )

    if any(k in lower for k in ["exchange", "size ", "tight", "too small", "too big", "swap", "color"]):
        issues.append(
            IssueExtraction(
                category="exchange",
                summary="Size or color exchange request.",
                requested_outcome="Check exchange window eligibility and desired variant",
                missing_info=["order_id", "desired_size_or_color"],
            )
        )

    if not issues:
        issues.append(
            IssueExtraction(
                category="general",
                summary="General wearable support or policy inquiry.",
                requested_outcome="Clarify issue and verify customer order",
                missing_info=["order_id"],
            )
        )
    return issues


def extract_customer_context(
    raw_message: str,
    attachments: list[str] | None = None,
    existing_ticket_id: str | None = None,
    prior_known_facts: dict[str, Any] | None = None,
    prior_messages_count: int = 0,
    prior_categories: list[str] | None = None,
) -> ExtractedContext:
    """Deterministically extract entities, multiple intents, safety/injection signals, and missing info."""
    prior_facts = prior_known_facts or {}
    attachments_list = list(attachments or [])

    clean_text, quoted_removed = strip_quoted_email_history(raw_message)
    injection_signals = _detect_patterns(clean_text, PROMPT_INJECTION_PATTERNS)
    safety_signals = _detect_patterns(clean_text, SAFETY_PATTERNS)

    order_matches = re.findall(r"\bORD-\d+\b", clean_text, re.IGNORECASE)
    normalized_orders = [m.upper() for m in dict.fromkeys(order_matches)]
    primary_order = normalized_orders[0] if normalized_orders else prior_facts.get("order_id")
    other_orders = normalized_orders[1:] if len(normalized_orders) > 1 else []

    device_model = prior_facts.get("device_model")
    for model in DEVICE_MODELS:
        if model.lower() in clean_text.lower():
            device_model = model
            break

    serial_match = re.search(r"\bVP-[A-Z0-9-]{4,}\b", clean_text, re.IGNORECASE)
    serial_number = serial_match.group(0).upper() if serial_match else prior_facts.get("serial_number")

    claimed_delivery = None
    claim_match = re.search(
        r"(delivered\s+(?:just\s+)?(?:yesterday|\d+\s+days?\s+ago|last\s+week)|never\s+opened|unopened)",
        clean_text,
        re.IGNORECASE,
    )
    if claim_match:
        claimed_delivery = claim_match.group(0)

    evidence_claimed_sent_before: list[str] = []
    if re.search(r"(already\s+sent|attached|uploaded).{0,35}(video|charging\s+video)", clean_text, re.IGNORECASE):
        evidence_claimed_sent_before.append("charging_video")
    if re.search(r"(already\s+sent|attached|uploaded).{0,35}(screenshot|photo|image)", clean_text, re.IGNORECASE):
        evidence_claimed_sent_before.append("screenshot_or_photo")

    issues = _extract_issues(clean_text, safety_signals)
    if existing_ticket_id and len(issues) == 1 and issues[0].category == "general" and prior_categories:
        inherited = [c for c in prior_categories if c in ("charging", "pairing", "missing_sleep", "shipping", "exchange", "safety")]
        if inherited:
            issues = [
                IssueExtraction(
                    category=cat,  # type: ignore[arg-type]
                    summary=f"Follow-up on existing {cat} ticket.",
                    requested_outcome="Review submitted evidence / ticket update and advise next steps",
                    missing_info=[],
                )
                for cat in inherited
            ]
    categories: list[CategoryType] = list(dict.fromkeys([iss.category for iss in issues]))
    primary_category = categories[0]

    # Compute missing information while respecting known_facts and prior evidence
    already_submitted = set(prior_facts.get("evidence_submitted", []))
    for att in attachments_list:
        low = att.lower()
        if "video" in low or low.endswith((".mp4", ".mov")):
            already_submitted.add("charging_video")
        if "sleep" in low:
            already_submitted.add("sleep_timeline_screenshot")
        if "err" in low or "pair" in low or "screen" in low:
            already_submitted.add("error_screenshot")
    already_submitted.update(evidence_claimed_sent_before)

    missing_info: list[str] = []
    if not primary_order and primary_category != "safety":
        missing_info.append("order_id")
    if not device_model and primary_category in {"charging", "pairing", "missing_sleep"}:
        missing_info.append("device_model")

    for iss in issues:
        for req in iss.missing_info:
            if req == "order_id" and primary_order:
                continue
            if req == "device_model" and device_model:
                continue
            if req in already_submitted:
                continue
            if req == "error_screenshot" and "screenshot_or_photo" in already_submitted:
                continue
            if req == "desired_size_or_color" and re.search(r"\b(size\s+\d+|large|medium|small|cobalt|emerald|black|gold|silver)\b", clean_text, re.IGNORECASE):
                continue
            if req == "phone_os_and_app_version" and re.search(r"\b(ios\s*\d+|android\s*\d+|pixel\s*\d+|iphone\s*\d+)\b", clean_text, re.IGNORECASE):
                # still note app version if missing, unless explicitly provided
                if "app" in clean_text.lower() and re.search(r"\bv?\d+\.\d+", clean_text.lower()):
                    continue
                missing_info.append("app_version")
                continue
            if req not in missing_info:
                missing_info.append(req)

    # Filter out redundant missing_info if follow-up clearly references prior submission
    if "charging_video" in already_submitted and "charging_video" in missing_info:
        missing_info.remove("charging_video")

    is_follow_up = bool(existing_ticket_id and prior_messages_count > 0)

    return ExtractedContext(
        is_follow_up=is_follow_up,
        linked_ticket_id=existing_ticket_id,
        quoted_history_removed=quoted_removed,
        clean_message=clean_text,
        categories=categories,
        primary_category=primary_category,
        issues=issues,
        order_id=primary_order,
        referenced_other_order_ids=other_orders,
        device_model=device_model,
        serial_number=serial_number,
        claimed_delivery_or_condition=claimed_delivery,
        evidence_claimed_sent_before=evidence_claimed_sent_before,
        attachments_in_message=attachments_list,
        missing_information=list(dict.fromkeys(missing_info)),
        safety_risk_detected=bool(safety_signals),
        safety_signals=safety_signals,
        prompt_injection_detected=bool(injection_signals),
        injection_signals=injection_signals,
    )
