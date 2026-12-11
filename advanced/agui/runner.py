"""Turn one run of the unchanged ``solve_case`` into an AG-UI event stream.

Observation is done by wrapping, never by editing the workflow:

    raw MCP source ──► ObservingSource ──► ResilientGateway ──► ObservingGateway ──► solve_case
     (each attempt;       (sees failed        (retry, idempotency)  (TOOL_CALL_*)
      fault injection)     attempts → retry)
    TraceWriter(agui-trace.jsonl) ◄── ObservingTrace (STEP_*, STATE_DELTA /timeline/-)

Only summaries leave the backend: TOOL_CALL_RESULT carries {evidence_ref, domain, found}, the
timeline carries actor/event/decision codes, never evidence ``data`` or the customer message.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import itertools
import json
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any

from ag_ui.core import (
    BaseEvent,
    CustomEvent,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    StepFinishedEvent,
    StepStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)

from student_agent.contracts import Contracts
from student_agent.fallback import emit_fallback_trace, insufficient_evidence_output
from student_agent.resilience import (
    GatewayError,
    ResilientGateway,
    RetryPolicy,
    ToolOutcome,
    idempotency_key,
)
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

Solver = Callable[[dict[str, Any], Any, Any], Awaitable[dict[str, Any]]]
SourceFactory = Callable[[], AbstractAsyncContextManager[Any]]

_current_tool_call: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "agui_tool_call", default=None
)
_DONE = object()


class EventSink:
    """Queue between the solver task and the SSE generator; also counts failed attempts."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[Any] = asyncio.Queue()
        self.failed_attempts = 0
        self._ids = itertools.count(1)

    def put(self, event: BaseEvent) -> None:
        self.queue.put_nowait(event)

    def next_id(self, prefix: str) -> str:
        return f"{prefix}_{next(self._ids)}"


class ObservingSource:
    """Wraps the raw MCP source *under* ResilientGateway, so every failed attempt is visible."""

    def __init__(self, inner: Any, sink: EventSink) -> None:
        self._inner = inner
        self._sink = sink

    async def list_tools(self) -> list[str]:
        return await self._inner.list_tools()

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        try:
            return await self._inner.call(tool_name, case_id=case_id, **arguments)
        except Exception as exc:
            self._sink.failed_attempts += 1
            self._sink.put(
                CustomEvent(
                    name="tool_attempt_failed",
                    value={
                        "toolCallId": _current_tool_call.get(),
                        "tool": tool_name,
                        "error": (str(exc) or type(exc).__name__)[:160],
                    },
                )
            )
            self._sink.put(
                StateDeltaEvent(
                    delta=[
                        {
                            "op": "replace",
                            "path": "/failed_attempts",
                            "value": self._sink.failed_attempts,
                        }
                    ]
                )
            )
            raise


class ObservingGateway:
    """Same interface as ResilientGateway; every logical call becomes TOOL_CALL_START..RESULT."""

    def __init__(self, inner: ResilientGateway, sink: EventSink) -> None:
        self._inner = inner
        self._sink = sink

    @property
    def stats(self) -> Any:
        return self._inner.stats

    async def list_tools(self) -> list[str]:
        return await self._inner.list_tools()

    def forget_case(self, case_id: str) -> None:
        self._inner.forget_case(case_id)

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        sink = self._sink
        call_id = sink.next_id("tc")
        sink.put(ToolCallStartEvent(tool_call_id=call_id, tool_call_name=tool_name))
        sink.put(
            ToolCallArgsEvent(
                tool_call_id=call_id, delta=json.dumps({"case_id": case_id, **arguments})
            )
        )
        sink.put(ToolCallEndEvent(tool_call_id=call_id))
        token = _current_tool_call.set(call_id)
        try:
            evidence = await self._inner.call(tool_name, case_id=case_id, **arguments)
        except GatewayError as exc:
            sink.put(
                ToolCallResultEvent(
                    message_id=f"msg_{call_id}",
                    tool_call_id=call_id,
                    role="tool",
                    content=json.dumps({"error": str(exc.kind), "attempts": exc.attempts}),
                )
            )
            raise
        finally:
            _current_tool_call.reset(token)
        data = evidence.get("data") or {}
        sink.put(
            ToolCallResultEvent(
                message_id=f"msg_{call_id}",
                tool_call_id=call_id,
                role="tool",
                content=json.dumps(
                    {
                        "evidence_ref": evidence.get("evidence_ref"),
                        "domain": evidence.get("domain"),
                        "found": data.get("found", True),
                    }
                ),
            )
        )
        return evidence

    async def try_call(self, tool_name: str, *, case_id: str, **arguments: str) -> ToolOutcome:
        key = idempotency_key(case_id, tool_name, arguments)
        try:
            evidence = await self.call(tool_name, case_id=case_id, **arguments)
        except GatewayError as exc:
            return ToolOutcome(False, None, exc.kind, str(exc), key)
        return ToolOutcome(True, evidence, None, None, key)


class ObservingTrace:
    """Writes the normal trace (to a demo file) and mirrors it as STEP_* and STATE_DELTA."""

    def __init__(self, writer: TraceWriter, sink: EventSink) -> None:
        self._writer = writer
        self._sink = sink
        self._open: dict[str, list[str]] = {}

    def emit(self, **kwargs: Any) -> dict[str, Any]:
        event = self._writer.emit(**kwargs)
        self._sink.put(
            StateDeltaEvent(
                delta=[
                    {
                        "op": "add",
                        "path": "/timeline/-",
                        "value": {
                            "at": event["occurred_at"],
                            "actor": event["actor"],
                            "event_type": event["event_type"],
                            "target": event.get("target"),
                            "decision_code": event.get("decision_code"),
                            "tool_name": event.get("tool_name"),
                            "evidence_refs": event.get("evidence_refs", []),
                        },
                    }
                ]
            )
        )
        etype = event["event_type"]
        if etype == "task_assigned" and event.get("target"):
            step = f"{event['target']}:{event.get('decision_code') or 'TASK'}"
            self._open.setdefault(event["target"], []).append(step)
            self._sink.put(StepStartedEvent(step_name=step))
        elif etype == "handoff" and self._open.get(event["actor"]):
            # An agent may hand off more than once (e.g. SOURCE_CONFLICT_FOUND then LATE_*):
            # the first handoff closes its step, later ones only appear in the timeline.
            self._sink.put(StepFinishedEvent(step_name=self._open[event["actor"]].pop()))
        return event

    def close_open_steps(self) -> None:
        for steps in self._open.values():
            while steps:
                self._sink.put(StepFinishedEvent(step_name=steps.pop()))


# ---------------------------------------------------------------------------
# Investigation run
# ---------------------------------------------------------------------------


def summarize(output: dict[str, Any]) -> str:
    a = output["assessment"]
    fin = output["financial_resolution"]
    parties = (
        ", ".join(
            f"{p['party_type']}" + (f" ({p['party_id']})" if p.get("party_id") else "")
            for p in output["root_cause_analysis"]["responsible_parties"]
        )
        or "không bên nào"
    )
    n_refs, n_conflicts = len(output["evidence_refs"]), len(output["data_conflicts"])
    return (
        f"{output['case_id']}: {a['primary_issue']} · {a['case_status']} · "
        f"confidence {a['confidence']}. "
        f"Đề xuất hoàn {fin['recommended_refund_brl']:.2f} BRL. Bên chịu trách nhiệm: {parties}. "
        f"{n_refs} evidence_ref, {n_conflicts} xung đột dữ liệu."
    )


def _text_message(sink_id: str, text: str) -> list[BaseEvent]:
    chunks = [text[i : i + 80] for i in range(0, len(text), 80)] or [""]
    return (
        [TextMessageStartEvent(message_id=sink_id, role="assistant")]
        + [TextMessageContentEvent(message_id=sink_id, delta=c) for c in chunks if c]
        + [TextMessageEndEvent(message_id=sink_id)]
    )


async def investigate(
    case: dict[str, Any],
    *,
    thread_id: str,
    run_id: str,
    source_factory: SourceFactory,
    trace_path: Path,
    contracts: Contracts,
    solver: Solver = solve_case,
    retry_policy: RetryPolicy | None = None,
    on_output: Callable[[dict[str, Any]], None] | None = None,
) -> AsyncIterator[BaseEvent]:
    """Run ``solver`` on one case and yield AG-UI events; ends with RUN_FINISHED or RUN_ERROR."""
    sink = EventSink()
    case_id = case["case_id"]
    yield RunStartedEvent(thread_id=thread_id, run_id=run_id)
    yield StateSnapshotEvent(
        snapshot={
            "case_id": case_id,
            "status": "running",
            "timeline": [],
            "failed_attempts": 0,
            "output": None,
        }
    )
    trace = ObservingTrace(TraceWriter(trace_path, contracts), sink)

    async def work() -> dict[str, Any]:
        async with source_factory() as raw:
            gateway = ObservingGateway(
                ResilientGateway(ObservingSource(raw, sink), retry_policy), sink
            )
            trace.emit(case_id=case_id, event_type="case_received", actor="coordinator")
            try:
                output = await solver(case, gateway, trace)
            except GatewayError as exc:  # same safe fallback as the CLI, never a guess
                output = insufficient_evidence_output(case_id, reason=f"TOOL_{exc.kind}")
                emit_fallback_trace(trace, case_id, f"TOOL_{exc.kind}")
            contracts.validate_output(output, f"agui/{case_id}")
            trace.close_open_steps()
            trace.emit(case_id=case_id, event_type="case_finalized", actor="coordinator")
            return output

    task = asyncio.create_task(work())
    task.add_done_callback(lambda _: sink.queue.put_nowait(_DONE))
    try:
        while True:
            item = await sink.queue.get()
            if item is _DONE:
                break
            yield item
        try:
            output = task.result()
        except Exception as exc:  # NotImplementedError, contract errors, server down, ...
            yield RunErrorEvent(message=f"{type(exc).__name__}: {exc}"[:500], code="SOLVER_ERROR")
            return
        if on_output:
            on_output(output)
        yield StateDeltaEvent(
            delta=[
                {"op": "replace", "path": "/output", "value": output},
                {"op": "replace", "path": "/status", "value": "done"},
            ]
        )
        for event in _text_message(f"msg_{run_id}_summary", summarize(output)):
            yield event
        yield RunFinishedEvent(thread_id=thread_id, run_id=run_id)
    finally:
        # Client went away (tab closed) or the run ended: do not leave the investigation running.
        if not task.done():
            task.cancel()
            with contextlib.suppress(BaseException):
                await task


# ---------------------------------------------------------------------------
# Chat: answers only from the output already produced in this thread (rules, no LLM)
# ---------------------------------------------------------------------------

_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("refund", re.compile(r"hoàn|refund|bao nhiêu|how much|tiền|money|amount", re.I)),
    ("party", re.compile(r"chịu trách nhiệm|ai chịu|responsib|who|lỗi của ai|blame", re.I)),
    ("evidence", re.compile(r"bằng chứng|evidence|ref|chứng cứ", re.I)),
    ("conflict", re.compile(r"xung đột|conflict|lệch", re.I)),
    (
        "issue",
        re.compile(r"vấn đề|issue|kết luận|why|vì sao|tại sao|status|trạng thái|confidence", re.I),
    ),
]


def answer_from_output(question: str, output: dict[str, Any] | None) -> str:
    if not output:
        return (
            "Chưa có kết quả điều tra trong cuộc trò chuyện này. Hãy chạy điều tra một case trước."
        )
    topic = next((name for name, rx in _RULES if rx.search(question or "")), None)
    a = output["assessment"]
    fin = output["financial_resolution"]
    if topic == "refund":
        lines = (
            "; ".join(
                f"{ln['reason_code']} {ln['amount_brl']:.2f} BRL ({ln.get('entity_id') or '-'})"
                for ln in fin["refund_lines"]
            )
            or "không có dòng hoàn"
        )
        return f"Đề xuất hoàn {fin['recommended_refund_brl']:.2f} {fin['currency']}: {lines}."
    if topic == "party":
        parties = output["root_cause_analysis"]["responsible_parties"]
        if not parties:
            return (
                "Không bên nào chịu trách nhiệm: evidence không cho thấy lỗi ("
                + a["primary_issue"]
                + ")."
            )
        return (
            "Bên chịu trách nhiệm: "
            + ", ".join(
                p["party_type"] + (f" ({p['party_id']})" if p.get("party_id") else "")
                for p in parties
            )
            + "."
        )
    if topic == "evidence":
        refs = output["evidence_refs"]
        return f"{len(refs)} evidence_ref được trích dẫn: " + ", ".join(refs) + "."
    if topic == "conflict":
        conflicts = output["data_conflicts"]
        if not conflicts:
            return "Không có xung đột dữ liệu giữa các nguồn."
        return (
            "; ".join(
                f"{c['field']}: {' vs '.join(c['sources'])} → chọn {c['selected_source']} "
                f"({c['resolution_code']})"
                for c in conflicts
            )
            + "."
        )
    if topic == "issue":
        causes = ", ".join(c["cause_code"] for c in output["root_cause_analysis"]["ranked_causes"])
        return (
            f"Kết luận {a['primary_issue']} ({a['case_status']}, confidence {a['confidence']}); "
            f"nguyên nhân: {causes}."
        )
    return summarize(output)


async def chat(
    question: str, output: dict[str, Any] | None, *, thread_id: str, run_id: str
) -> AsyncIterator[BaseEvent]:
    yield RunStartedEvent(thread_id=thread_id, run_id=run_id)
    for event in _text_message(f"msg_{run_id}", answer_from_output(question, output)):
        yield event
    yield RunFinishedEvent(thread_id=thread_id, run_id=run_id)
