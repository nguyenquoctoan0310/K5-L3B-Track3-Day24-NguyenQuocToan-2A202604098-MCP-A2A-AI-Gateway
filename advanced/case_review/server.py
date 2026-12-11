"""MCP server `case-review`: a human reviews agent outputs before they are submitted.

Read-only over ``outputs/`` and ``traces/trace.jsonl``; the only write is ``review/flags.jsonl``.
It never talks to the Evidence Gateway and never creates or edits an ``ev_...`` reference.

Tools
- ``review_case(case_id)``  model + app; bound to ``ui://case-review/review.html``
- ``flag_case(case_id, reason_code)``  app only (``_meta.ui.visibility = ["app"]``), idempotent
- ``list_cases()`` / ``list_flagged()``  model

Run (stdio, for an MCP Apps host):     python -m advanced.case_review
Run (streamable HTTP on :8002/mcp):    python -m advanced.case_review --http
"""

from __future__ import annotations

import json
import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent

from student_agent.cases import CASE_ID_PATTERN

UI_URI = "ui://case-review/review.html"
REASON_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")
HTML_PATH = Path(__file__).with_name("review.html")
UNLINKED = "unlinked"


def _check_case_id(case_id: str) -> str:
    if not isinstance(case_id, str) or not CASE_ID_PATTERN.fullmatch(case_id):
        raise ToolError(f"invalid case_id: must match {CASE_ID_PATTERN.pattern}")
    return case_id


def _check_reason(reason_code: str) -> str:
    if not isinstance(reason_code, str) or not REASON_CODE_PATTERN.fullmatch(reason_code):
        raise ToolError(f"invalid reason_code: must match {REASON_CODE_PATTERN.pattern}")
    return reason_code


class CaseReviewStore:
    """File access for the review server. Paths are built only from validated ids."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.outputs = self.root / "outputs"
        self.trace_path = self.root / "traces" / "trace.jsonl"
        self.flags_path = self.root / "review" / "flags.jsonl"
        self._lock = threading.Lock()

    # --- reads ---------------------------------------------------------------
    def case_ids(self) -> list[str]:
        return sorted(
            p.stem for p in self.outputs.glob("*.json") if CASE_ID_PATTERN.fullmatch(p.stem)
        )

    def output(self, case_id: str) -> dict[str, Any]:
        _check_case_id(case_id)
        path = (self.outputs / f"{case_id}.json").resolve()
        if path.parent != self.outputs.resolve() or not path.is_file():
            raise ToolError(f"no output for case {case_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    def trace(self, case_id: str) -> list[dict[str, Any]]:
        _check_case_id(case_id)
        if not self.trace_path.is_file():
            return []
        events = []
        with self.trace_path.open(encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    event = json.loads(line)
                    if event.get("case_id") == case_id:
                        events.append(event)
        return events

    def flags(self) -> list[dict[str, Any]]:
        if not self.flags_path.is_file():
            return []
        return [
            json.loads(line)
            for line in self.flags_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    # --- the only write ------------------------------------------------------
    def flag(self, case_id: str, reason_code: str) -> tuple[dict[str, Any], bool]:
        _check_case_id(case_id)
        _check_reason(reason_code)
        self.output(case_id)  # only cases that exist can be flagged
        with self._lock:
            for existing in self.flags():
                if existing["case_id"] == case_id and existing["reason_code"] == reason_code:
                    return existing, False
            record = {
                "case_id": case_id,
                "reason_code": reason_code,
                "flagged_at": datetime.now(UTC)
                .isoformat(timespec="seconds")
                .replace("+00:00", "Z"),
            }
            self.flags_path.parent.mkdir(parents=True, exist_ok=True)
            with self.flags_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            return record, True


def build_review(store: CaseReviewStore, case_id: str) -> dict[str, Any]:
    """structuredContent of review_case: conclusion, money, timeline, ref -> consuming agents."""
    out = store.output(case_id)
    events = store.trace(case_id)
    consumed_by: dict[str, list[str]] = {}
    for e in events:
        if e.get("event_type") == "tool_result_consumed":
            for ref in e.get("evidence_refs") or []:
                consumed_by.setdefault(ref, [])
                label = f"{e.get('actor')}:{e.get('tool_name') or '?'}"
                if label not in consumed_by[ref]:
                    consumed_by[ref].append(label)
    refs = [
        {
            "evidence_ref": ref,
            "consumed_by": consumed_by.get(ref, []),
            "linked": ref in consumed_by,
            "status": "linked" if ref in consumed_by else UNLINKED,
        }
        for ref in out.get("evidence_refs", [])
    ]
    fin = out.get("financial_resolution", {})
    timeline = [
        {
            "at": e.get("occurred_at"),
            "actor": e.get("actor"),
            "event_type": e.get("event_type"),
            "target": e.get("target"),
            "decision_code": e.get("decision_code"),
            "tool_name": e.get("tool_name"),
        }
        for e in events
    ]
    flagged = [f["reason_code"] for f in store.flags() if f["case_id"] == case_id]
    return {
        "case_id": case_id,
        "assessment": out.get("assessment", {}),
        "refund": {
            "currency": fin.get("currency", "BRL"),
            "recommended_refund_brl": fin.get("recommended_refund_brl", 0),
            "refund_lines": fin.get("refund_lines", []),
        },
        "responsible_parties": out.get("root_cause_analysis", {}).get("responsible_parties", []),
        "data_conflicts": out.get("data_conflicts", []),
        "resolution_actions": out.get("resolution_actions", []),
        "timeline": timeline,
        "evidence_refs": refs,
        "unlinked_refs": [r["evidence_ref"] for r in refs if not r["linked"]],
        "flags": flagged,
    }


def _summary_text(review: dict[str, Any]) -> str:
    a = review["assessment"]
    lines = [
        f"{review['case_id']}: {a.get('primary_issue')} / {a.get('case_status')} "
        f"(confidence {a.get('confidence')})",
        f"Refund: {review['refund']['recommended_refund_brl']} BRL in "
        f"{len(review['refund']['refund_lines'])} line(s)",
        "Responsible: "
        + (
            ", ".join(
                f"{p['party_type']}:{p.get('party_id') or '-'}"
                for p in review["responsible_parties"]
            )
            or "none"
        ),
        f"Data conflicts: {len(review['data_conflicts'])}",
        f"Trace events: {len(review['timeline'])}",
        f"Evidence refs: {len(review['evidence_refs'])}, unlinked: {len(review['unlinked_refs'])}"
        + (f" ({', '.join(review['unlinked_refs'])})" if review["unlinked_refs"] else ""),
    ]
    if review["flags"]:
        lines.append("Flagged: " + ", ".join(review["flags"]))
    return "\n".join(lines)


def build_server(root: Path | str = ".") -> MCPServer:
    store = CaseReviewStore(Path(root))
    apps = Apps()

    @apps.tool(
        resource_uri=UI_URI,
        name="review_case",
        description="Review one case's agent output: conclusion, refund lines, responsible "
        "parties, data conflicts, trace timeline, and which agent consumed each "
        "evidence_ref (or 'unlinked').",
    )
    def review_case(case_id: str) -> CallToolResult:
        review = build_review(store, case_id)
        return CallToolResult(
            content=[TextContent(type="text", text=_summary_text(review))],
            structured_content=review,
        )

    @apps.tool(
        resource_uri=UI_URI,
        visibility=["app"],
        name="flag_case",
        description="Mark a case for human re-review (UI only). Idempotent per "
        "(case_id, reason_code); writes review/flags.jsonl, never outputs/.",
    )
    def flag_case(case_id: str, reason_code: str) -> CallToolResult:
        record, created = store.flag(case_id, reason_code)
        text = (
            f"Flagged {case_id} with {reason_code}."
            if created
            else f"{case_id} was already flagged with {reason_code}; nothing changed."
        )
        return CallToolResult(
            content=[TextContent(type="text", text=text)],
            structured_content={**record, "created": created},
        )

    apps.add_html_resource(
        UI_URI,
        HTML_PATH.read_text(encoding="utf-8"),
        name="case-review",
        title="Case review",
        description="Operator review screen for one case.",
        prefers_border=True,
    )

    server = MCPServer(
        "case-review",
        extensions=[apps],
        instructions="Read-only review of Day 24 agent outputs. Use list_cases, then "
        "review_case(case_id). Flagging is done by the operator in the UI.",
    )

    @server.tool(description="List reviewed cases with their primary issue, status and confidence.")
    def list_cases() -> dict[str, Any]:
        rows = []
        for cid in store.case_ids():
            a = store.output(cid).get("assessment", {})
            rows.append(
                {
                    "case_id": cid,
                    "primary_issue": a.get("primary_issue"),
                    "case_status": a.get("case_status"),
                    "confidence": a.get("confidence"),
                }
            )
        return {"cases": rows, "count": len(rows)}

    @server.tool(description="List cases the operator flagged for re-review.")
    def list_flagged() -> dict[str, Any]:
        flags = store.flags()
        return {"flags": flags, "count": len(flags)}

    return server
