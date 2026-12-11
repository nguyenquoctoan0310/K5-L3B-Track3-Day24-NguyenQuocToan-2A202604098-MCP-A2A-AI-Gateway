"""L3A multi-agent workflow: coordinator -> specialist agents -> verifier.

Every fact used in a conclusion comes from MCP evidence; the customer's message is only used
to decide *which* domains to investigate (claim topic), never as a source of amounts or dates.

Agents and tool permissions
- coordinator   : no tools; reads the claim, assigns tasks, assembles the output
- order-agent   : get_order, get_order_items
- payment-agent : get_payments
- shipment-agent: get_shipment
- refund-agent  : get_refunds
- policy-agent  : get_policy
- verifier      : no tools; checks invariants and downgrades the conclusion if one fails
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter

# ---------------------------------------------------------------------------
# Claim reading (rules only; the claim decides what to check, not what is true)
# ---------------------------------------------------------------------------

CLAIM_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("refund", re.compile(r"refund|canceled|cancelled|out of stock|unavailable", re.I)),
    ("payment", re.compile(
        r"charged twice|double charge|same charge twice|more than one charge|several payments"
        r"|charged more|does not match|amount taken|wrong with the payment", re.I)),
    ("late", re.compile(r"\blate\b|after the promised date|delayed", re.I)),
    ("not_received", re.compile(r"never received|not received|didn't receive", re.I)),
]


def read_claim(message: str) -> str:
    # "late ... refund of the shipping" is a delivery claim, so check late before refund.
    if CLAIM_PATTERNS[2][1].search(message):
        return "late"
    for topic, pattern in CLAIM_PATTERNS:
        if pattern.search(message):
            return topic
    return "unknown"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _dt(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00").replace("T", " ")).replace(tzinfo=None)


def _money(value: float) -> float:
    return round(float(value) + 1e-9, 2)


@dataclass
class CaseContext:
    """What the coordinator knows about one case; filled by the specialist agents."""

    case: dict[str, Any]
    gateway: ResilientGateway
    trace: TraceWriter
    evidence: dict[str, dict[str, Any]] = field(default_factory=dict)  # tool/topic -> envelope
    received_refs: set[str] = field(default_factory=set)

    @property
    def cid(self) -> str:
        return self.case["case_id"]

    def data(self, key: str) -> dict[str, Any]:
        return (self.evidence.get(key) or {}).get("data") or {}

    def ref(self, key: str) -> str | None:
        env = self.evidence.get(key)
        return env["evidence_ref"] if env else None

    # --- trace helpers ----------------------------------------------------
    def assign(self, agent: str, code: str, **attributes: str) -> None:
        self.trace.emit(case_id=self.cid, event_type="task_assigned", actor="coordinator",
                        target=agent, decision_code=code, attributes=attributes or None)

    def handoff(self, agent: str, code: str) -> None:
        self.trace.emit(case_id=self.cid, event_type="handoff", actor=agent,
                        target="coordinator", decision_code=code)

    async def fetch(self, agent: str, tool: str, key: str | None = None, **args: str) -> dict[str, Any]:
        """Call one MCP tool through the resilient gateway and record that the agent used it.

        GatewayError propagates: the CLI then writes the insufficient_evidence fallback, so a
        source that stays down never becomes a guessed answer.
        """
        envelope = await self.gateway.call(tool, case_id=self.cid, **args)
        self.evidence[key or tool] = envelope
        self.received_refs.add(envelope["evidence_ref"])
        self.trace.emit(case_id=self.cid, event_type="tool_result_consumed", actor=agent,
                        tool_name=tool, evidence_refs=[envelope["evidence_ref"]])
        return envelope["data"]


# ---------------------------------------------------------------------------
# Specialist agents
# ---------------------------------------------------------------------------


async def order_agent(ctx: CaseContext, order_id: str, claim: str) -> bool:
    ctx.assign("order-agent", "LOOKUP_ORDER", claim_topic=claim)
    order = await ctx.fetch("order-agent", "get_order", order_id=order_id)
    if order.get("found") is False:
        ctx.handoff("order-agent", "ORDER_NOT_FOUND")
        return False
    await ctx.fetch("order-agent", "get_order_items", order_id=order_id)
    ctx.handoff("order-agent", f"ORDER_{str(order.get('order_status', 'unknown')).upper()}")
    return True


@dataclass
class PaymentFindings:
    captures: list[dict[str, Any]]
    captured_total: float
    expected_total: float
    duplicates: list[dict[str, Any]]  # the extra capture(s) of a duplicated authorization

    @property
    def overcharge(self) -> float:
        return _money(self.captured_total - self.expected_total)


async def payment_agent(ctx: CaseContext, order_id: str) -> PaymentFindings:
    ctx.assign("payment-agent", "CHECK_PAYMENTS")
    data = await ctx.fetch("payment-agent", "get_payments", order_id=order_id)
    captures = [p for p in data.get("payments", []) if p.get("status") == "captured"]
    items = ctx.data("get_order_items").get("items", [])
    expected = _money(sum(float(i["price"]) + float(i["freight_value"]) for i in items))
    seen: dict[tuple[str, float], dict[str, Any]] = {}
    duplicates = []
    for p in sorted(captures, key=lambda p: (p.get("captured_at") or "", p.get("payment_sequential", 0))):
        sig = (p.get("authorization_id"), _money(p["payment_value"]))
        if sig in seen:
            duplicates.append(p)
        else:
            seen[sig] = p
    findings = PaymentFindings(captures, _money(sum(p["payment_value"] for p in captures)),
                               expected, duplicates)
    if duplicates:
        code = "DUPLICATE_CAPTURE"
    elif items and findings.overcharge > 0.009:
        code = "CAPTURED_ABOVE_ORDER_TOTAL"
    elif len(captures) > 1:
        code = "SPLIT_CAPTURES_RECONCILED"
    else:
        code = "SINGLE_CAPTURE" if captures else "NO_CAPTURE"
    ctx.handoff("payment-agent", code)
    return findings


@dataclass
class ShipmentFindings:
    found: bool
    delivered_at: datetime | None = None
    estimated: datetime | None = None
    handed_at: datetime | None = None
    latest_limit: datetime | None = None
    late_days: int = 0
    conflicts: list[dict[str, Any]] = field(default_factory=list)

    @property
    def late(self) -> bool:
        return self.late_days > 0

    @property
    def seller_late(self) -> bool:
        return bool(self.handed_at and self.latest_limit and self.handed_at > self.latest_limit)


async def shipment_agent(ctx: CaseContext, order_id: str) -> ShipmentFindings:
    ctx.assign("shipment-agent", "CHECK_SHIPMENT")
    ship = await ctx.fetch("shipment-agent", "get_shipment", order_id=order_id)
    order = ctx.data("get_order")
    items = ctx.data("get_order_items").get("items", [])
    if ship.get("found") is False:
        ctx.handoff("shipment-agent", "SHIPMENT_NOT_FOUND")
        return ShipmentFindings(found=False)

    # Source conflicts between the order record and carrier tracking.
    pairs = [
        ("delivered_at", "order.order_delivered_customer_date", "shipment.delivered_at",
         order.get("order_delivered_customer_date"), ship.get("delivered_at")),
        ("handed_to_carrier_at", "order.order_delivered_carrier_date", "shipment.handed_to_carrier_at",
         order.get("order_delivered_carrier_date"), ship.get("handed_to_carrier_at")),
        ("estimated_delivery_date", "order.order_estimated_delivery_date",
         "shipment.estimated_delivery_date",
         order.get("order_estimated_delivery_date"), ship.get("estimated_delivery_date")),
    ]
    conflicts = []
    for fld, src_o, src_s, val_o, val_s in pairs:
        if val_o and val_s and _dt(val_o) != _dt(val_s):
            conflicts.append({"field": fld, "sources": [src_o, src_s],
                              "selected_source": src_s,
                              "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE"})

    # Carrier tracking wins (policy data_sources); fall back to the order record if absent.
    delivered = _dt(ship.get("delivered_at") or order.get("order_delivered_customer_date"))
    estimated = _dt(ship.get("estimated_delivery_date") or order.get("order_estimated_delivery_date"))
    handed = _dt(ship.get("handed_to_carrier_at") or order.get("order_delivered_carrier_date"))
    limits = [_dt(i.get("shipping_limit_date")) for i in items if i.get("shipping_limit_date")]
    latest_limit = max(limits) if limits else _dt(ship.get("shipping_limit_date"))
    late_days = (delivered.date() - estimated.date()).days if delivered and estimated else 0

    findings = ShipmentFindings(True, delivered, estimated, handed, latest_limit,
                                max(late_days, 0), conflicts)
    if conflicts:
        ctx.handoff("shipment-agent", "SOURCE_CONFLICT_FOUND")
    if not delivered:
        code = "NOT_DELIVERED"
    elif not findings.late:
        code = "DELIVERED_ON_TIME"
    else:
        code = "LATE_SELLER_HANDOVER" if findings.seller_late else "LATE_IN_TRANSIT"
    ctx.handoff("shipment-agent", code)
    return findings


async def refund_agent(ctx: CaseContext, order_id: str) -> dict[str, Any] | None:
    ctx.assign("refund-agent", "CHECK_REFUNDS")
    data = await ctx.fetch("refund-agent", "get_refunds", order_id=order_id)
    refunds = data.get("refunds", [])
    if not refunds:
        ctx.handoff("refund-agent", "NO_REFUND_RECORD")
        return None
    # Most recent refund request is the one the customer is asking about.
    refund = max(refunds, key=lambda r: r.get("requested_at") or "")
    ctx.handoff("refund-agent", f"REFUND_{str(refund.get('status', 'unknown')).upper()}")
    return refund


async def policy_agent(ctx: CaseContext, topic: str, rule: str) -> str:
    ctx.assign("policy-agent", f"POLICY_{topic.upper()}")
    await ctx.fetch("policy-agent", "get_policy", key=f"policy:{topic}", topic=topic)
    ref = ctx.ref(f"policy:{topic}")
    ctx.trace.emit(case_id=ctx.cid, event_type="policy_decided", actor="policy-agent",
                   decision_code=rule, evidence_refs=[ref] if ref else None)
    ctx.handoff("policy-agent", rule)
    return ref or ""


# ---------------------------------------------------------------------------
# Output assembly
# ---------------------------------------------------------------------------


def _output(ctx: CaseContext, *, issue: str, status: str, confidence: float,
            causes: list[str], parties: list[tuple[str, str | None]], refs: list[str | None],
            refund_lines: list[tuple[str, float, str | None]], actions: list[str],
            conflicts: list[dict[str, Any]] | None = None,
            entities: dict[str, list[str]] | None = None) -> dict[str, Any]:
    lines = [{"reason_code": r, "amount_brl": _money(a), "entity_id": e} for r, a, e in refund_lines]
    ents = {"order_ids": [], "item_ids": [], "seller_ids": [], "payment_references": [],
            "shipment_ids": []}
    for k, v in (entities or {}).items():
        ents[k] = list(dict.fromkeys(x for x in v if x))[:20]
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": ctx.cid,
        "assessment": {"primary_issue": issue, "case_status": status, "confidence": confidence},
        "affected_entities": ents,
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": c, "rank": i + 1} for i, c in enumerate(causes[:5])],
            "responsible_parties": [{"party_type": t, "party_id": p} for t, p in parties[:5]],
        },
        "evidence_refs": list(dict.fromkeys(r for r in refs if r))[:30],
        "data_conflicts": (conflicts or [])[:5],
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": _money(sum(line["amount_brl"] for line in lines)),
            "refund_lines": lines,
        },
        "resolution_actions": list(dict.fromkeys(actions))[:8],
    }


def _base_entities(ctx: CaseContext, order_id: str) -> dict[str, list[str]]:
    items = ctx.data("get_order_items").get("items", [])
    return {
        "order_ids": [order_id],
        "item_ids": [i["item_id"] for i in items if i.get("item_id")],
        "seller_ids": [i["seller_id"] for i in items if i.get("seller_id")],
    }


# ---------------------------------------------------------------------------
# Verifier
# ---------------------------------------------------------------------------


def verifier(ctx: CaseContext, out: dict[str, Any]) -> dict[str, Any]:
    """Check invariants; on failure downgrade to needs_investigation instead of 'fixing' it."""
    problems: list[str] = []
    fin = out["financial_resolution"]
    status = out["assessment"]["case_status"]
    issue = out["assessment"]["primary_issue"]
    conf = out["assessment"]["confidence"]

    if _money(sum(line["amount_brl"] for line in fin["refund_lines"])) != _money(fin["recommended_refund_brl"]):
        problems.append("REFUND_SUM_MISMATCH")
    if status == "no_action" and fin["recommended_refund_brl"] > 0:
        problems.append("NO_ACTION_WITH_REFUND")
    if status == "action_required" and not out["resolution_actions"]:
        problems.append("ACTION_REQUIRED_WITHOUT_ACTION")
    if not out["evidence_refs"]:
        problems.append("NO_EVIDENCE_CITED")
    if any(ref not in ctx.received_refs for ref in out["evidence_refs"]):
        problems.append("REF_NOT_RECEIVED_IN_CASE")
    if issue == "insufficient_evidence" and (conf > 0.5 or fin["recommended_refund_brl"] > 0):
        problems.append("INSUFFICIENT_EVIDENCE_TOO_CONFIDENT")
    if not 0 <= conf <= 1:
        problems.append("CONFIDENCE_OUT_OF_RANGE")
    # Entities must come from evidence of this case.
    order = ctx.data("get_order")
    if out["affected_entities"]["order_ids"] and order.get("order_id") not in out["affected_entities"]["order_ids"]:
        problems.append("ORDER_NOT_IN_EVIDENCE")
    known_pay = {p.get("payment_reference") for p in ctx.data("get_payments").get("payments", [])}
    known_pay |= {r.get("payment_reference") for r in ctx.data("get_refunds").get("refunds", [])}
    if any(p not in known_pay for p in out["affected_entities"]["payment_references"]):
        problems.append("PAYMENT_NOT_IN_EVIDENCE")

    if problems:
        out["assessment"]["case_status"] = "needs_investigation"
        out["assessment"]["confidence"] = min(conf, 0.3)
        out["resolution_actions"] = list(dict.fromkeys(out["resolution_actions"] + ["ESCALATE_TO_MANUAL_REVIEW"]))[:8]
        decision = "DOWNGRADED_" + problems[0]
    else:
        decision = "PASS"
    ctx.trace.emit(case_id=ctx.cid, event_type="verification_completed", actor="verifier",
                   decision_code=decision[:80], evidence_refs=out["evidence_refs"][:20],
                   attributes={"checks_failed": len(problems)})
    return out


# ---------------------------------------------------------------------------
# Coordinator
# ---------------------------------------------------------------------------


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    ctx = CaseContext(case, gateway, trace)
    claim = read_claim(case.get("customer_message", ""))
    order_ids = case.get("referenced_order_ids") or []

    if not order_ids:
        # Nothing to look up: no evidence can be fetched, so the CLI-style fallback applies.
        from .fallback import insufficient_evidence_output
        out = insufficient_evidence_output(ctx.cid, reason="NO_ORDER_REFERENCED")
        trace.emit(case_id=ctx.cid, event_type="verification_completed", actor="verifier",
                   decision_code="NO_ORDER_REFERENCED")
        return out

    order_id = order_ids[0]

    # 1. Order agent: existence is the first gate.
    if not await order_agent(ctx, order_id, claim):
        out = _output(
            ctx, issue="insufficient_evidence", status="needs_investigation", confidence=0.3,
            causes=["ORDER_NOT_FOUND"], parties=[("unknown", None)],
            refs=[ctx.ref("get_order")], refund_lines=[],
            actions=["REQUEST_ORDER_DETAILS_FROM_CUSTOMER", "ESCALATE_TO_MANUAL_REVIEW"])
        return verifier(ctx, out)

    order = ctx.data("get_order")
    status = str(order.get("order_status", "")).lower()
    ents = _base_entities(ctx, order_id)

    # 2. Refund-related: canceled/unavailable orders or explicit refund claims.
    if status in ("canceled", "unavailable") or claim == "refund":
        refund = await refund_agent(ctx, order_id)
        if refund is not None:
            out = await _decide_refund(ctx, order_id, refund, ents)
            return verifier(ctx, out)
        if status in ("canceled", "unavailable"):
            pay = await payment_agent(ctx, order_id)
            out = await _decide_not_fulfilled(ctx, order_id, status, pay, ents)
            return verifier(ctx, out)

    # 3. Delivered (or other) orders: investigate the domain the customer complains about.
    if claim in ("late", "not_received"):
        ship = await shipment_agent(ctx, order_id)
        out = await _decide_delivery(ctx, order_id, claim, ship, ents)
        return verifier(ctx, out)

    pay = await payment_agent(ctx, order_id)
    out = await _decide_payment(ctx, order_id, pay, ents)
    return verifier(ctx, out)


# ---------------------------------------------------------------------------
# Business rules (amounts/parties/actions follow get_policy)
# ---------------------------------------------------------------------------


async def _decide_refund(ctx: CaseContext, order_id: str, refund: dict[str, Any],
                         ents: dict[str, list[str]]) -> dict[str, Any]:
    pol = await policy_agent(ctx, "refund_sla", "REFUND_SLA_15_DAYS")
    ents = {**ents, "payment_references": [refund.get("payment_reference")]}
    refs = [ctx.ref("get_refunds"), ctx.ref("get_order"), pol]
    rstatus = str(refund.get("status", "")).lower()
    received = _dt(ctx.case.get("received_at"))
    expected_by = _dt(refund.get("expected_by"))

    if rstatus == "failed":
        return _output(
            ctx, issue="refund_failed", status="action_required", confidence=0.95,
            causes=["REFUND_FAILED_" + str(refund.get("failure_reason") or "UNKNOWN").upper()],
            parties=[("payment_provider", None)], refs=refs,
            refund_lines=[("REISSUE_FAILED_REFUND", float(refund["amount"]), refund.get("refund_id"))],
            actions=["REISSUE_REFUND", "NOTIFY_CUSTOMER"], entities=ents)
    if rstatus == "pending":
        within = bool(received and expected_by and received <= expected_by)
        if within:
            return _output(
                ctx, issue="refund_pending", status="no_action", confidence=0.9,
                causes=["REFUND_WITHIN_SLA"], parties=[("platform", None)], refs=refs,
                refund_lines=[], actions=["INFORM_CUSTOMER_EXPECTED_REFUND_DATE"], entities=ents)
        # Pending past the SLA: evidence does not say why; do not guess.
        return _output(
            ctx, issue="refund_pending", status="needs_investigation", confidence=0.5,
            causes=["REFUND_PAST_SLA"], parties=[("unknown", None)], refs=refs,
            refund_lines=[], actions=["ESCALATE_TO_MANUAL_REVIEW"], entities=ents)
    # Refund already completed or unknown status.
    return _output(
        ctx, issue="unsupported_claim", status="no_action", confidence=0.7,
        causes=[f"REFUND_{rstatus.upper() or 'UNKNOWN'}"], parties=[], refs=refs,
        refund_lines=[], actions=["INFORM_CUSTOMER_REFUND_STATUS"], entities=ents)


async def _decide_not_fulfilled(ctx: CaseContext, order_id: str, status: str,
                                pay: PaymentFindings, ents: dict[str, list[str]]) -> dict[str, Any]:
    issue = "canceled_order_paid" if status == "canceled" else "unavailable_order_paid"
    ents = {**ents, "payment_references": [p["payment_reference"] for p in pay.captures]}
    refs = [ctx.ref("get_order"), ctx.ref("get_payments")]
    if issue == "unavailable_order_paid":
        refs.append(ctx.ref("get_order_items"))  # items: [] is evidence too
    if pay.captured_total <= 0:
        refs.append(await policy_agent(ctx, "refund", "NO_CAPTURE_NOTHING_TO_REFUND"))
        return _output(
            ctx, issue="unsupported_claim", status="no_action", confidence=0.8,
            causes=["NO_CAPTURE_FOUND"], parties=[], refs=refs, refund_lines=[],
            actions=["INFORM_CUSTOMER_NO_CHARGE"], entities=ents)
    refs.append(await policy_agent(ctx, "refund", "REFUND_FULL_CAPTURED_AMOUNT"))
    cause = "ORDER_CANCELED_AFTER_CAPTURE" if status == "canceled" else "ITEM_UNAVAILABLE_AFTER_CAPTURE"
    reason = "CANCELED_ORDER_FULL_REFUND" if status == "canceled" else "UNAVAILABLE_ORDER_FULL_REFUND"
    return _output(
        ctx, issue=issue, status="action_required", confidence=0.95,
        causes=[cause], parties=[("platform", None)], refs=refs,
        refund_lines=[(reason, pay.captured_total, order_id)],
        actions=["REFUND_FULL_CAPTURED_AMOUNT", "NOTIFY_CUSTOMER"], entities=ents)


async def _decide_delivery(ctx: CaseContext, order_id: str, claim: str, ship: ShipmentFindings,
                           ents: dict[str, list[str]]) -> dict[str, Any]:
    shipment = ctx.data("get_shipment")
    ents = {**ents, "shipment_ids": [shipment.get("shipment_id")] if ship.found else []}
    refs = [ctx.ref("get_order"), ctx.ref("get_shipment")]
    conflicts = ship.conflicts
    confidence_cut = 0.05 if conflicts else 0.0
    if conflicts:
        refs.append(await policy_agent(ctx, "data_sources", "CARRIER_TRACKING_AUTHORITATIVE"))

    if claim == "not_received":
        if ship.found and ship.delivered_at:
            return _output(
                ctx, issue="unsupported_claim", status="no_action", confidence=0.85 - confidence_cut,
                causes=["CARRIER_CONFIRMS_DELIVERY"], parties=[], refs=refs, refund_lines=[],
                actions=["SHARE_DELIVERY_PROOF_WITH_CUSTOMER"], conflicts=conflicts, entities=ents)
        return _output(
            ctx, issue="insufficient_evidence", status="needs_investigation", confidence=0.3,
            causes=["NO_DELIVERY_RECORD"], parties=[("unknown", None)], refs=refs,
            refund_lines=[], actions=["ESCALATE_TO_MANUAL_REVIEW"], conflicts=conflicts,
            entities=ents)

    # Late-delivery claim.
    if not ship.found or not ship.delivered_at or not ship.estimated:
        return _output(
            ctx, issue="insufficient_evidence", status="needs_investigation", confidence=0.3,
            causes=["NO_DELIVERY_RECORD"], parties=[("unknown", None)], refs=refs,
            refund_lines=[], actions=["ESCALATE_TO_MANUAL_REVIEW"], conflicts=conflicts,
            entities=ents)

    if not ship.late:
        refs.append(await policy_agent(ctx, "late_delivery", "DELIVERED_BY_ESTIMATE_NOT_LATE"))
        return _output(
            ctx, issue="unsupported_claim", status="no_action", confidence=0.85 - confidence_cut,
            causes=["DELIVERED_ON_OR_BEFORE_ESTIMATE"], parties=[], refs=refs, refund_lines=[],
            actions=["INFORM_CUSTOMER_DELIVERY_ON_TIME"], conflicts=conflicts, entities=ents)

    items = ctx.data("get_order_items").get("items", [])
    freight = _money(sum(float(i["freight_value"]) for i in items))
    refs.append(ctx.ref("get_order_items"))
    if ship.seller_late:
        refs.append(await policy_agent(ctx, "late_delivery", "SELLER_HANDED_OVER_AFTER_LIMIT"))
        latest = max(items, key=lambda i: i.get("shipping_limit_date") or "") if items else {}
        sellers = list(dict.fromkeys(i["seller_id"] for i in items
                                     if i.get("shipping_limit_date") == latest.get("shipping_limit_date")))
        issue, cause = "late_delivery_seller", "SELLER_LATE_HANDOVER_TO_CARRIER"
        parties: list[tuple[str, str | None]] = [("seller", s) for s in sellers] or [("seller", None)]
    else:
        refs.append(await policy_agent(ctx, "late_delivery", "CARRIER_DELAY_AFTER_ON_TIME_HANDOVER"))
        issue, cause = "late_delivery_logistics", "CARRIER_TRANSIT_DELAY"
        parties = [("logistics_provider", shipment.get("carrier_id"))]
    return _output(
        ctx, issue=issue, status="action_required", confidence=0.92 - confidence_cut,
        causes=[cause], parties=parties, refs=refs,
        refund_lines=[("LATE_DELIVERY_FREIGHT_REFUND", freight, order_id)],
        actions=["REFUND_FREIGHT", "NOTIFY_CUSTOMER"], conflicts=conflicts, entities=ents)


async def _decide_payment(ctx: CaseContext, order_id: str, pay: PaymentFindings,
                          ents: dict[str, list[str]]) -> dict[str, Any]:
    ents = {**ents, "payment_references": [p["payment_reference"] for p in pay.captures]}
    refs = [ctx.ref("get_payments"), ctx.ref("get_order_items")]

    if pay.duplicates:
        refs.append(await policy_agent(ctx, "payments", "REFUND_DUPLICATE_CAPTURE"))
        dup_lines = [("DUPLICATE_CAPTURE_REFUND", float(p["payment_value"]), p["payment_reference"])
                     for p in pay.duplicates]
        return _output(
            ctx, issue="duplicate_charge", status="action_required", confidence=0.95,
            causes=["DUPLICATE_CAPTURE_SAME_AUTHORIZATION"],
            parties=[("payment_provider", None)], refs=refs, refund_lines=dup_lines,
            actions=["REFUND_DUPLICATE_CAPTURE", "NOTIFY_CUSTOMER"],
            entities={**ents, "payment_references": [p["payment_reference"] for p in pay.duplicates]
                      + ents["payment_references"]})
    if pay.expected_total > 0 and pay.overcharge > 0.009:
        refs.append(await policy_agent(ctx, "payments", "REFUND_OVERCHARGE_DIFFERENCE"))
        target = max(pay.captures, key=lambda p: p["payment_value"])
        return _output(
            ctx, issue="payment_mismatch", status="action_required", confidence=0.93,
            causes=["CAPTURED_ABOVE_ITEMS_PLUS_FREIGHT"], parties=[("payment_provider", None)],
            refs=refs, refund_lines=[("OVERCHARGE_REFUND", pay.overcharge, target["payment_reference"])],
            actions=["REFUND_OVERCHARGE", "NOTIFY_CUSTOMER"], entities=ents)
    if len(pay.captures) > 1 and abs(pay.overcharge) <= 0.009:
        refs.append(await policy_agent(ctx, "payments", "SPLIT_PAYMENT_VALID"))
        return _output(
            ctx, issue="valid_split_payment", status="no_action", confidence=0.92,
            causes=["SPLIT_PAYMENT_SUM_MATCHES_ORDER_TOTAL"], parties=[], refs=refs,
            refund_lines=[], actions=["EXPLAIN_SPLIT_PAYMENT_TO_CUSTOMER"], entities=ents)
    if pay.captures and abs(pay.overcharge) <= 0.009:
        refs.append(await policy_agent(ctx, "payments", "CAPTURE_MATCHES_ORDER_TOTAL"))
        return _output(
            ctx, issue="unsupported_claim", status="no_action", confidence=0.85,
            causes=["CAPTURE_MATCHES_ORDER_TOTAL"], parties=[], refs=refs, refund_lines=[],
            actions=["INFORM_CUSTOMER_CHARGE_CORRECT"], entities=ents)
    # Under-capture, no capture, or no items to compare with: not enough to conclude.
    return _output(
        ctx, issue="insufficient_evidence", status="needs_investigation", confidence=0.3,
        causes=["PAYMENT_TOTAL_NOT_RECONCILABLE"], parties=[("unknown", None)], refs=refs,
        refund_lines=[], actions=["ESCALATE_TO_MANUAL_REVIEW"], entities=ents)
