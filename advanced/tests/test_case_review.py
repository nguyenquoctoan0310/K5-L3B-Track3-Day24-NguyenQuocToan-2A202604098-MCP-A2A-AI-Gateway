"""In-process tests for the case-review MCP Apps server (bonus 1)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mcp import Client

from advanced.case_review.server import UI_URI, build_server

pytestmark = pytest.mark.anyio

LINKED = "ev_MOCK_" + "a" * 32
UNLINKED = "ev_MOCK_" + "b" * 32


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "outputs").mkdir()
    (tmp_path / "traces").mkdir()
    output = {
        "schema_version": "day24-l3a-output-v2",
        "case_id": "L3A_MOCK_001",
        "assessment": {
            "primary_issue": "canceled_order_paid",
            "case_status": "action_required",
            "confidence": 0.95,
        },
        "affected_entities": {
            "order_ids": ["o1"],
            "item_ids": [],
            "seller_ids": [],
            "payment_references": [],
            "shipment_ids": [],
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": "ORDER_CANCELED", "rank": 1}],
            "responsible_parties": [{"party_type": "platform", "party_id": None}],
        },
        "evidence_refs": [LINKED, UNLINKED],
        "data_conflicts": [],
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": 56.47,
            "refund_lines": [
                {
                    "reason_code": "CANCELED_ORDER_FULL_REFUND",
                    "amount_brl": 56.47,
                    "entity_id": "o1",
                }
            ],
        },
        "resolution_actions": ["REFUND_FULL_CAPTURED_AMOUNT"],
    }
    (tmp_path / "outputs" / "L3A_MOCK_001.json").write_text(json.dumps(output), encoding="utf-8")
    events = [
        {
            "case_id": "L3A_MOCK_001",
            "event_type": "task_assigned",
            "actor": "coordinator",
            "target": "order-agent",
            "decision_code": "LOOKUP_ORDER",
            "occurred_at": "2026-12-11T07:00:00Z",
        },
        {
            "case_id": "L3A_MOCK_001",
            "event_type": "tool_result_consumed",
            "actor": "order-agent",
            "tool_name": "get_order",
            "evidence_refs": [LINKED],
            "occurred_at": "2026-12-11T07:00:01Z",
        },
        {
            "case_id": "L3A_MOCK_002",
            "event_type": "tool_result_consumed",
            "actor": "payment-agent",
            "tool_name": "get_payments",
            "evidence_refs": [UNLINKED],
            "occurred_at": "2026-12-11T07:00:02Z",
        },
        {
            "case_id": "L3A_MOCK_001",
            "event_type": "verification_completed",
            "actor": "verifier",
            "decision_code": "PASS",
            "occurred_at": "2026-12-11T07:00:03Z",
        },
    ]
    (tmp_path / "traces" / "trace.jsonl").write_text(
        "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8"
    )
    return tmp_path


async def test_tools_carry_ui_meta(root: Path) -> None:
    async with Client(build_server(root)) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert {"review_case", "flag_case", "list_cases", "list_flagged"} <= set(tools)
    assert tools["review_case"].meta["ui"]["resourceUri"] == UI_URI
    assert tools["flag_case"].meta["ui"]["visibility"] == ["app"]
    assert tools["flag_case"].meta["ui"]["resourceUri"] == UI_URI


async def test_ui_resource_is_mcp_app_html(root: Path) -> None:
    async with Client(build_server(root)) as client:
        result = await client.read_resource(UI_URI)
    content = result.contents[0]
    assert content.mime_type == "text/html;profile=mcp-app"
    html = content.text
    assert html.lstrip().lower().startswith("<!doctype html>")
    assert "ui/initialize" in html and "event.source !== window.parent" in html
    assert "innerHTML" not in html and "<script src" not in html  # self-contained, no innerHTML


async def test_review_case_detects_unlinked_ref(root: Path) -> None:
    async with Client(build_server(root)) as client:
        result = await client.call_tool("review_case", {"case_id": "L3A_MOCK_001"})
    assert not result.is_error
    review = result.structured_content
    by_ref = {r["evidence_ref"]: r for r in review["evidence_refs"]}
    assert by_ref[LINKED]["consumed_by"] == ["order-agent:get_order"]
    # Consumed only in ANOTHER case's trace, so it is unlinked for this case.
    assert by_ref[UNLINKED]["status"] == "unlinked"
    assert review["unlinked_refs"] == [UNLINKED]
    assert [e["event_type"] for e in review["timeline"]] == [
        "task_assigned",
        "tool_result_consumed",
        "verification_completed",
    ]
    assert review["refund"]["recommended_refund_brl"] == 56.47
    assert "unlinked: 1" in result.content[0].text  # meaningful text for hosts without Apps


@pytest.mark.parametrize("bad", ["../secrets", "..\\secrets", "l3a_mock_001", "A", "L3A/../../x"])
async def test_path_traversal_rejected(root: Path, bad: str) -> None:
    async with Client(build_server(root)) as client:
        result = await client.call_tool("review_case", {"case_id": bad})
    assert result.is_error
    assert "invalid case_id" in result.content[0].text


async def test_flag_case_is_idempotent_and_leaves_outputs(root: Path) -> None:
    before = (root / "outputs" / "L3A_MOCK_001.json").read_bytes()
    async with Client(build_server(root)) as client:
        first = await client.call_tool(
            "flag_case", {"case_id": "L3A_MOCK_001", "reason_code": "WRONG_REFUND_AMOUNT"}
        )
        second = await client.call_tool(
            "flag_case", {"case_id": "L3A_MOCK_001", "reason_code": "WRONG_REFUND_AMOUNT"}
        )
        bad = await client.call_tool(
            "flag_case", {"case_id": "L3A_MOCK_001", "reason_code": "bad code"}
        )
        flagged = await client.call_tool("list_flagged", {})
    assert first.structured_content["created"] is True
    assert second.structured_content["created"] is False
    assert bad.is_error
    lines = (root / "review" / "flags.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert flagged.structured_content["count"] == 1
    assert (root / "outputs" / "L3A_MOCK_001.json").read_bytes() == before


async def test_list_cases(root: Path) -> None:
    async with Client(build_server(root)) as client:
        result = await client.call_tool("list_cases", {})
    assert result.structured_content["cases"][0]["primary_issue"] == "canceled_order_paid"
