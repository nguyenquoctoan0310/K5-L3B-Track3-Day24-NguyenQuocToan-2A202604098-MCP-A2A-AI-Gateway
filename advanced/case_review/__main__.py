"""python -m advanced.case_review [--http] [--port 8002] [--root .]"""

from __future__ import annotations

import argparse
from pathlib import Path

from .server import build_server


def main() -> None:
    parser = argparse.ArgumentParser(description="case-review MCP Apps server")
    parser.add_argument("--root", default=".", help="repo root holding outputs/ and traces/")
    parser.add_argument(
        "--http", action="store_true", help="serve streamable HTTP instead of stdio"
    )
    parser.add_argument("--port", type=int, default=8002)
    args = parser.parse_args()
    server = build_server(Path(args.root))
    if args.http:
        server.run("streamable-http", host="127.0.0.1", port=args.port)
    else:
        server.run("stdio")


if __name__ == "__main__":
    main()
