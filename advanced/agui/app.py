"""AG-UI web app: timeline of one investigation + chat over its output.

    day24 mock-server --fault-rate 0.05     # terminal 1 (Evidence Gateway)
    python -m advanced.agui                 # terminal 2, then open http://127.0.0.1:8010/

POST /agent takes a RunAgentInput and answers with SSE:
- ``forwardedProps.caseId`` set  → investigate that case with the real solve_case;
- otherwise                       → answer the last user message from the thread's output.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

from ag_ui.core import BaseEvent, RunAgentInput, RunErrorEvent, RunStartedEvent
from ag_ui.encoder import EventEncoder
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.routing import Route

from student_agent.cases import CASE_ID_PATTERN, load_case_set
from student_agent.config import Settings
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import connect_gateway
from student_agent.workflow import solve_case

from .runner import Solver, SourceFactory, chat, investigate

STATIC = Path(__file__).with_name("index.html")


class AgentService:
    """Holds per-thread outputs so follow-up questions are answered from the same run."""

    def __init__(
        self,
        root: Path,
        *,
        source_factory: SourceFactory | None = None,
        cases: dict[str, dict[str, Any]] | None = None,
        solver: Solver = solve_case,
        trace_path: Path | None = None,
        retry_policy: Any = None,
    ) -> None:
        self.root = root.resolve()
        self.contracts = Contracts(self.root / "contracts" / "schemas")
        self._cases = cases
        self._source_factory = source_factory
        self.solver = solver
        self.trace_path = trace_path or self.root / "traces" / "agui-trace.jsonl"
        self.retry_policy = retry_policy
        self.threads: dict[str, dict[str, Any]] = {}

    @property
    def cases(self) -> dict[str, dict[str, Any]]:
        if self._cases is None:
            self._cases = dict(load_case_set(self.root).cases)
        return self._cases

    def source_factory(self) -> SourceFactory:
        if self._source_factory is not None:
            return self._source_factory
        settings = Settings.load(self.root)
        return lambda: connect_gateway(settings.mcp_endpoint, settings.team_api_key, self.contracts)

    async def run(self, run_input: RunAgentInput) -> AsyncIterator[BaseEvent]:
        thread_id, run_id = run_input.thread_id, run_input.run_id
        props = run_input.forwarded_props or {}
        case_id = props.get("caseId") if isinstance(props, dict) else None
        if case_id:
            if not CASE_ID_PATTERN.fullmatch(str(case_id)) or case_id not in self.cases:
                yield RunStartedEvent(thread_id=thread_id, run_id=run_id)
                yield RunErrorEvent(message=f"unknown case_id {case_id!r}", code="BAD_CASE_ID")
                return
            store = self.threads.setdefault(thread_id, {})
            store.update(case_id=case_id, output=None)

            def keep(output: dict[str, Any]) -> None:
                store["output"] = output

            async for event in investigate(
                self.cases[case_id],
                thread_id=thread_id,
                run_id=run_id,
                source_factory=self.source_factory(),
                trace_path=self.trace_path,
                contracts=self.contracts,
                solver=self.solver,
                retry_policy=self.retry_policy,
                on_output=keep,
            ):
                yield event
            return
        question = next(
            (
                m.content
                for m in reversed(run_input.messages or [])
                if getattr(m, "role", None) == "user" and isinstance(m.content, str)
            ),
            "",
        )
        output = self.threads.get(thread_id, {}).get("output")
        async for event in chat(question, output, thread_id=thread_id, run_id=run_id):
            yield event


def build_app(service: AgentService) -> Starlette:
    encoder = EventEncoder()

    async def index(_: Request) -> FileResponse:
        return FileResponse(STATIC, media_type="text/html")

    async def list_cases(_: Request) -> JSONResponse:
        return JSONResponse({"cases": sorted(service.cases)})

    async def agent(request: Request) -> StreamingResponse:
        body = await request.json()
        body.setdefault("threadId", str(uuid.uuid4()))
        body.setdefault("runId", str(uuid.uuid4()))
        for key, default in (
            ("state", {}),
            ("messages", []),
            ("tools", []),
            ("context", []),
            ("forwardedProps", {}),
        ):
            body.setdefault(key, default)
        run_input = RunAgentInput.model_validate(body)

        async def stream() -> AsyncIterator[str]:
            async for event in service.run(run_input):
                yield encoder.encode(event)

        return StreamingResponse(
            stream(), media_type=encoder.get_content_type(), headers={"Cache-Control": "no-cache"}
        )

    return Starlette(
        routes=[
            Route("/", index),
            Route("/cases", list_cases),
            Route("/agent", agent, methods=["POST"]),
        ]
    )


def main(
    argv: list[str] | None = None, factory: Callable[[Path], AgentService] = AgentService
) -> None:
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser(description="AG-UI investigation timeline")
    parser.add_argument("--root", default=".")
    parser.add_argument("--port", type=int, default=8010)
    args = parser.parse_args(argv)
    uvicorn.run(
        build_app(factory(Path(args.root))), host="127.0.0.1", port=args.port, log_level="info"
    )
