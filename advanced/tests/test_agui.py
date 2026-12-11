"""AG-UI stream tests (bonus 2): run the real solve_case on a fake evidence source."""

from __future__ import annotations

import contextlib
import copy
import json
import secrets
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from ag_ui.core import RunAgentInput, UserMessage
from ag_ui.encoder import EventEncoder

from advanced.agui.app import AgentService
from advanced.agui.runner import answer_from_output
from student_agent.resilience import RetryPolicy

pytestmark = pytest.mark.anyio
REPO = Path(__file__).resolve().parents[2]
ORDER = "82b564e3b8efa4e060e5c950cb6fa9ad"
CASE = {
    "case_id": "L3A_MOCK_001",
    "channel": "email",
    "received_at": "2018-07-21T10:32:58Z",
    "customer_id": "c1",
    "referenced_order_ids": [ORDER],
    "customer_message": f"My order {ORDER} was canceled but I was still charged R$ 56.47.",
}
DATA = {
    "get_order": {
        "order_id": ORDER,
        "order_status": "canceled",
        "customer_id": "c1",
        "order_estimated_delivery_date": "2018-08-10 00:00:00",
    },
    "get_order_items": {
        "order_id": ORDER,
        "found": True,
        "items": [
            {
                "item_id": f"{ORDER}#1",
                "order_item_id": 1,
                "product_id": "p1",
                "seller_id": "s1",
                "shipping_limit_date": "2018-07-25 10:45:15",
                "price": 40.0,
                "freight_value": 16.47,
            }
        ],
    },
    "get_refunds": {"order_id": ORDER, "found": True, "refunds": []},
    "get_payments": {
        "order_id": ORDER,
        "found": True,
        "payments": [
            {
                "payment_reference": "pay_1",
                "authorization_id": "auth_1",
                "payment_sequential": 1,
                "payment_type": "credit_card",
                "payment_installments": 1,
                "payment_value": 56.47,
                "status": "captured",
                "captured_at": "2018-07-15 10:45:15",
            }
        ],
    },
    "get_policy": {
        "topic": "refund",
        "canceled_or_unavailable_after_payment": "Refund the full amount captured.",
    },
}
REQUIRED_TIMELINE = {
    "task_assigned",
    "tool_result_consumed",
    "handoff",
    "verification_completed",
    "case_finalized",
}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class FakeSource:
    """Stands in for the MCP client; optionally fails the first attempt of some tools with 503."""

    def __init__(self, fail_first: set[str] | None = None) -> None:
        self.fail_first = set(fail_first or ())
        self.calls: Counter[str] = Counter()

    async def list_tools(self) -> list[str]:
        return sorted(DATA)

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        self.calls[tool_name] += 1
        if tool_name in self.fail_first and self.calls[tool_name] == 1:
            raise RuntimeError("503 service unavailable, try again")
        return {
            "schema_version": "day24-mcp-evidence-v1",
            "evidence_ref": "ev_FAKE_" + secrets.token_urlsafe(18),
            "result_hash": "sha256:" + "0" * 64,
            "domain": tool_name.removeprefix("get_"),
            "data": copy.deepcopy(DATA[tool_name]),
        }


def service(tmp_path: Path, source: FakeSource | None = None, solver: Any = None) -> AgentService:
    src = source or FakeSource()

    @contextlib.asynccontextmanager
    async def factory():
        yield src

    kwargs = {"solver": solver} if solver else {}
    return AgentService(
        REPO,
        source_factory=factory,
        cases={CASE["case_id"]: CASE},
        trace_path=tmp_path / "agui-trace.jsonl",
        retry_policy=RetryPolicy(base_delay=0.01, max_delay=0.02),
        **kwargs,
    )


def run_input(
    thread: str, *, case_id: str | None = None, question: str | None = None
) -> RunAgentInput:
    messages = [UserMessage(id="u1", role="user", content=question)] if question else []
    return RunAgentInput(
        thread_id=thread,
        run_id="run_" + secrets.token_hex(4),
        state={},
        messages=messages,
        tools=[],
        context=[],
        forwarded_props={"caseId": case_id} if case_id else {},
    )


async def collect(svc: AgentService, inp: RunAgentInput) -> list[dict[str, Any]]:
    encoder = EventEncoder()
    events = []
    async for event in svc.run(inp):
        wire = encoder.encode(event)  # must serialize as SSE
        assert wire.startswith("data: ") and wire.endswith("\n\n")
        events.append(json.loads(wire[len("data: ") :]))
    return events


def apply_patch(doc: Any, ops: list[dict[str, Any]]) -> Any:
    doc = copy.deepcopy(doc)
    for op in ops:
        *parents, last = [
            p.replace("~1", "/").replace("~0", "~") for p in op["path"].split("/")[1:]
        ]
        target = doc
        for p in parents:
            target = target[int(p)] if isinstance(target, list) else target[p]
        if op["op"] == "add" and isinstance(target, list):
            target.append(op["value"]) if last == "-" else target.insert(int(last), op["value"])
        elif op["op"] in ("add", "replace"):
            target[last] = op["value"]
        elif op["op"] == "remove":
            del target[int(last) if isinstance(target, list) else last]
    return doc


def assert_ordering(events: list[dict[str, Any]]) -> None:
    types = [e["type"] for e in events]
    assert types[0] == "RUN_STARTED"
    assert types[-1] in ("RUN_FINISHED", "RUN_ERROR")
    assert types.count("RUN_FINISHED") + types.count("RUN_ERROR") == 1
    # text messages: START -> CONTENT+ -> END with one messageId
    open_msg = None
    contents = 0
    for e in events:
        if e["type"] == "TEXT_MESSAGE_START":
            assert open_msg is None
            open_msg, contents = e["messageId"], 0
        elif e["type"] == "TEXT_MESSAGE_CONTENT":
            assert e["messageId"] == open_msg
            contents += 1
        elif e["type"] == "TEXT_MESSAGE_END":
            assert e["messageId"] == open_msg and contents >= 1
            open_msg = None
    assert open_msg is None
    # every toolCallId: START, ARGS, END, RESULT in that order
    seq: dict[str, list[str]] = {}
    for e in events:
        if e["type"].startswith("TOOL_CALL_"):
            seq.setdefault(e["toolCallId"], []).append(e["type"])
    for call_id, kinds in seq.items():
        assert kinds == [
            "TOOL_CALL_START",
            "TOOL_CALL_ARGS",
            "TOOL_CALL_END",
            "TOOL_CALL_RESULT",
        ], call_id
    # steps: matched by stepName, finished after started
    open_steps: Counter[str] = Counter()
    for e in events:
        if e["type"] == "STEP_STARTED":
            open_steps[e["stepName"]] += 1
        elif e["type"] == "STEP_FINISHED":
            assert open_steps[e["stepName"]] > 0, e["stepName"]
            open_steps[e["stepName"]] -= 1
    assert not +open_steps


async def test_investigation_stream_respects_ordering_rules(tmp_path: Path) -> None:
    events = await collect(service(tmp_path), run_input("t1", case_id="L3A_MOCK_001"))
    assert_ordering(events)
    assert events[-1]["type"] == "RUN_FINISHED"
    results = [json.loads(e["content"]) for e in events if e["type"] == "TOOL_CALL_RESULT"]
    assert results and all(
        set(r) == {"evidence_ref", "domain", "found"} for r in results
    )  # summaries only
    assert any(e["type"] == "STEP_STARTED" for e in events)
    assert (tmp_path / "agui-trace.jsonl").is_file()  # demo trace kept out of traces/trace.jsonl


async def test_snapshot_plus_deltas_rebuild_final_state(tmp_path: Path) -> None:
    events = await collect(service(tmp_path), run_input("t2", case_id="L3A_MOCK_001"))
    state: Any = None
    for e in events:
        if e["type"] == "STATE_SNAPSHOT":
            state = e["snapshot"]
        elif e["type"] == "STATE_DELTA":
            state = apply_patch(state, e["delta"])
    assert state["status"] == "done"
    assert state["output"]["case_id"] == "L3A_MOCK_001"
    assert state["output"]["assessment"]["primary_issue"] == "canceled_order_paid"
    assert {t["event_type"] for t in state["timeline"]} >= REQUIRED_TIMELINE


async def test_follow_up_question_answered_from_output(tmp_path: Path) -> None:
    svc = service(tmp_path)
    await collect(svc, run_input("t3", case_id="L3A_MOCK_001"))
    events = await collect(svc, run_input("t3", question="Hoàn bao nhiêu?"))
    assert_ordering(events)
    text = "".join(e["delta"] for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert "56.47" in text
    other = await collect(svc, run_input("another-thread", question="Hoàn bao nhiêu?"))
    assert "Chưa có kết quả" in "".join(
        e["delta"] for e in other if e["type"] == "TEXT_MESSAGE_CONTENT"
    )
    who = answer_from_output("ai chịu trách nhiệm?", svc.threads["t3"]["output"])
    assert "platform" in who


async def test_solver_error_ends_with_run_error(tmp_path: Path) -> None:
    async def broken(case: Any, gateway: Any, trace: Any) -> dict[str, Any]:
        await gateway.call("get_order", case_id=case["case_id"], order_id=ORDER)
        raise NotImplementedError("Implement the L3A multi-agent workflow in solve_case()")

    events = await collect(
        service(tmp_path, solver=broken), run_input("t4", case_id="L3A_MOCK_001")
    )
    assert_ordering(events)
    assert events[-1]["type"] == "RUN_ERROR"
    assert "NotImplementedError" in events[-1]["message"]


async def test_transient_fault_is_retried_and_run_completes(tmp_path: Path) -> None:
    source = FakeSource(fail_first={"get_order", "get_payments"})
    events = await collect(service(tmp_path, source), run_input("t5", case_id="L3A_MOCK_001"))
    assert_ordering(events)
    assert events[-1]["type"] == "RUN_FINISHED"
    failed = [e for e in events if e["type"] == "CUSTOM" and e["name"] == "tool_attempt_failed"]
    assert {f["value"]["tool"] for f in failed} == {"get_order", "get_payments"}
    assert all(f["value"]["toolCallId"] for f in failed)
    assert source.calls["get_order"] == 2 and source.calls["get_payments"] == 2


async def test_unknown_case_is_rejected(tmp_path: Path) -> None:
    events = await collect(service(tmp_path), run_input("t6", case_id="../etc"))
    assert_ordering(events)
    assert [e["type"] for e in events] == ["RUN_STARTED", "RUN_ERROR"]
