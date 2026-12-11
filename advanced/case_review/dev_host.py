"""Minimal MCP Apps host for the demo (stands in for ext-apps `examples/basic-host`).

    python -m advanced.case_review.dev_host            # http://127.0.0.1:8020/

It connects to the case-review server in-process (``mcp.Client``), renders the tool's
``ui://`` resource in a sandboxed iframe (``sandbox="allow-scripts"``, opaque origin) and speaks
the MCP Apps JSON-RPC over postMessage: answers ``ui/initialize``, sends
``ui/notifications/tool-input`` / ``tool-result``, proxies the view's ``tools/call`` and resizes on
``ui/notifications/size-changed``.

Visibility is enforced here, as a real host would: ``/model/call`` (the "model" side, used when the
operator picks a case) refuses app-only tools such as ``flag_case``; ``/app/call`` (requests coming
from the iframe) only allows tools bound to the same ``ui://`` resource.
"""

from __future__ import annotations

import argparse
import contextlib
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from mcp import Client
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from .server import UI_URI, build_server

HOST_HTML = Path(__file__).with_name("dev_host.html")


def build_host(root: Path) -> Starlette:
    state: dict[str, Any] = {}

    @contextlib.asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        async with Client(build_server(root)) as client:
            tools = (await client.list_tools()).tools
            state["client"] = client
            state["visibility"] = {
                t.name: (t.meta or {}).get("ui", {}).get("visibility", ["model", "app"])
                for t in tools
            }
            state["ui_tools"] = {
                t.name for t in tools if (t.meta or {}).get("ui", {}).get("resourceUri") == UI_URI
            }
            yield

    async def index(_: Request) -> HTMLResponse:
        return HTMLResponse(HOST_HTML.read_text(encoding="utf-8"))

    async def resource(_: Request) -> JSONResponse:
        result = await state["client"].read_resource(UI_URI)
        content = result.contents[0]
        return JSONResponse({"mimeType": content.mime_type, "html": content.text})

    async def call(request: Request, side: str) -> JSONResponse:
        body = await request.json()
        name, arguments = body.get("name"), body.get("arguments") or {}
        visibility = state["visibility"].get(name)
        if (
            visibility is None
            or side not in visibility
            or (side == "app" and name not in state["ui_tools"])
        ):
            return JSONResponse(
                {"error": {"code": -32601, "message": f"tool {name!r} not available to {side}"}},
                status_code=403,
            )
        result = await state["client"].call_tool(name, arguments)
        return JSONResponse(
            {"result": result.model_dump(by_alias=True, exclude_none=True, mode="json")}
        )

    async def model_call(request: Request) -> JSONResponse:
        return await call(request, "model")

    async def app_call(request: Request) -> JSONResponse:
        return await call(request, "app")

    return Starlette(
        lifespan=lifespan,
        routes=[
            Route("/", index),
            Route("/resource", resource),
            Route("/model/call", model_call, methods=["POST"]),
            Route("/app/call", app_call, methods=["POST"]),
        ],
    )


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="Minimal MCP Apps host for case-review")
    parser.add_argument("--root", default=".")
    parser.add_argument("--port", type=int, default=8020)
    args = parser.parse_args()
    uvicorn.run(
        build_host(Path(args.root).resolve()), host="127.0.0.1", port=args.port, log_level="warning"
    )


if __name__ == "__main__":
    main()
