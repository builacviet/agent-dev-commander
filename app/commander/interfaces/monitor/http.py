"""Layer: Interfaces.
Responsibility: Monitor HTTP/CLI transport, safe responses and fixed static assets.
Dependencies: application monitor queries, composition wiring and standard library.
"""

import argparse
import base64
import hashlib
import json
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from commander.application.monitor.queries import DetailRequest, DetailResult, Metadata
from commander.composition.monitor_deps import MonitorQueries, monitor_queries

ASSET_ROOT = Path(__file__).with_name("static")
ASSETS = {
    "/": ((ASSET_ROOT / "index.html").read_bytes(), "text/html; charset=utf-8"),
    "/monitor.js": (
        (ASSET_ROOT / "monitor.js").read_bytes(),
        "text/javascript; charset=utf-8",
    ),
    "/monitor.css": (
        (ASSET_ROOT / "monitor.css").read_bytes(),
        "text/css; charset=utf-8",
    ),
}
CSP_HASH = base64.b64encode(hashlib.sha256(ASSETS["/monitor.js"][0]).digest()).decode()


def metadata_response(meta: Metadata) -> dict:
    lifecycle = asdict(meta.lifecycle)
    lifecycle["observed_at"] = (
        meta.lifecycle.observed_at.isoformat() if meta.lifecycle.observed_at else None
    )
    return {
        "task": meta.task,
        "run": meta.run,
        "model": meta.model,
        "effort": meta.effort,
        "started_at": meta.started_at.isoformat() if meta.started_at else None,
        "latest": meta.latest,
        "invocation_state": meta.invocation_state,
        "lifecycle": lifecycle,
    }


def detail_response(result: DetailResult) -> dict:
    data = {
        **metadata_response(result.metadata),
        "state": result.state,
        "exit_code": result.exit_code,
        "duration_seconds": result.duration_seconds,
        "partial": result.partial,
        "event_count": result.event_count,
        "tool_starts": result.tool_starts,
        "usage": asdict(result.usage),
        "events": list(result.events),
    }
    if result.activity is not None:
        data["activity"] = [
            {key: value for key, value in asdict(row).items() if value is not None}
            for row in result.activity
        ]
    return data


def handler(queries: MonitorQueries):
    class MonitorHandler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(3)
            super().setup()

        def log_message(self, *_args):
            pass

        def reply(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                f"default-src 'none'; script-src 'sha256-{CSP_HASH}'; "
                "style-src 'self'; connect-src 'self'; frame-ancestors 'none'",
            )
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            host = f"127.0.0.1:{self.server.server_port}"
            if self.headers.get("Host") != host or self.headers.get("Origin") not in (
                None,
                "http://" + host,
            ):
                self.reply(403, b"Forbidden", "text/plain")
                return
            try:
                target = urlsplit(self.path)
                if target.scheme or target.netloc or target.fragment:
                    raise ValueError("invalid target")
                if target.path in ASSETS and not target.query:
                    self.reply(200, *ASSETS[target.path])
                    return
                if target.path == "/api/history" and not target.query:
                    data = [metadata_response(row) for row in queries.history.execute()]
                elif target.path == "/api/run":
                    query = parse_qs(target.query, strict_parsing=True)
                    if (
                        set(query) not in ({"task", "run"}, {"task", "run", "view"})
                        or any(len(values) != 1 for values in query.values())
                        or query.get("view", ["activity"]) != ["activity"]
                    ):
                        raise ValueError("invalid query")
                    data = detail_response(
                        queries.detail.execute(
                            DetailRequest(
                                query["task"][0],
                                query["run"][0],
                                activity="view" in query,
                            )
                        )
                    )
                else:
                    self.reply(404, b"Not found", "text/plain")
                    return
                body = json.dumps(data, allow_nan=False).encode()
            except (OSError, ValueError, TypeError, OverflowError, RecursionError):
                self.reply(400, b"Evidence unavailable", "text/plain")
                return
            self.reply(200, body, "application/json")

    return MonitorHandler


def bind_address(container_bind: bool) -> str:
    return "0.0.0.0" if container_bind else "127.0.0.1"


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Local read-only monitor of dispatcher evidence, not workflow completion."
    )
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--container-bind",
        action="store_true",
        help="Compose only: bind inside container; publish host loopback port only",
    )
    args = parser.parse_args()
    root = Path.home() / ".local" / "state" / "commander-dispatch"
    with HTTPServer(
        (bind_address(args.container_bind), args.port), handler(monitor_queries(root))
    ) as server:
        print(f"Commander Monitor: http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()
