"""Authenticated loopback-only HTTP polling bridge for the browser PoC."""

from __future__ import annotations

import argparse
import hmac
import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from callback.emitter import synthetic_event
from callback.events import EventQueue

HOST = "127.0.0.1"
PORT = 8765
_EXTENSION_ID = re.compile(r"^[a-p]{32}$")
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{32,128}$")


def _make_handler(queue: EventQueue, extension_id: str) -> type[BaseHTTPRequestHandler]:
    allowed_origin = f"chrome-extension://{extension_id}"
    expected_host = f"{HOST}:{PORT}"

    class CallbackHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, _format: str, *_args: Any) -> None:
            return

        def _send_json(self, status: int, payload: object, *, cors: bool) -> None:
            body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            if cors:
                self.send_header("Access-Control-Allow-Origin", allowed_origin)
                self.send_header("Vary", "Origin")
            self.end_headers()
            self.wfile.write(body)
            self.close_connection = True

        def _origin_and_host_valid(self, *, allow_missing_origin: bool = False) -> bool:
            hosts = self.headers.get_all("Host", [])
            origins = self.headers.get_all("Origin", [])
            # Privileged extension fetches may omit Origin. Bearer auth is
            # still required on every GET; preflight requires the exact origin.
            return hosts == [expected_host] and (
                origins == [allowed_origin] or (allow_missing_origin and not origins)
            )

        def do_OPTIONS(self) -> None:
            if not self._origin_and_host_valid():
                self._send_json(403, {"error": "forbidden"}, cors=False)
                return
            requested_headers = {
                item.strip().lower()
                for item in self.headers.get(
                    "Access-Control-Request-Headers", ""
                ).split(",")
                if item.strip()
            }
            if self.headers.get(
                "Access-Control-Request-Method"
            ) != "GET" or requested_headers != {"authorization"}:
                self._send_json(403, {"error": "forbidden"}, cors=False)
                return
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", allowed_origin)
            self.send_header("Access-Control-Allow-Methods", "GET")
            self.send_header("Access-Control-Allow-Headers", "Authorization")
            self.send_header("Access-Control-Max-Age", "60")
            self.send_header("Vary", "Origin")
            if self.headers.get("Access-Control-Request-Private-Network") == "true":
                self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Content-Length", "0")
            self.end_headers()
            self.close_connection = True

        def do_GET(self) -> None:
            if not self._origin_and_host_valid(allow_missing_origin=True):
                self._send_json(403, {"error": "forbidden"}, cors=False)
                return
            if self.path != "/v1/events":
                self._send_json(404, {"error": "not found"}, cors=True)
                return
            token = os.environ.get("CALLBACK_TOKEN", "")
            authorizations = self.headers.get_all("Authorization", [])
            authorization = authorizations[0] if len(authorizations) == 1 else ""
            supplied = authorization.removeprefix("Bearer ")
            if (
                not _TOKEN.fullmatch(token)
                or not authorization.startswith("Bearer ")
                or not _TOKEN.fullmatch(supplied)
                or not hmac.compare_digest(supplied, token)
            ):
                self._send_json(401, {"error": "unauthorized"}, cors=True)
                return
            self._send_json(
                200,
                {"events": queue.snapshot()},
                cors=True,
            )

        def do_POST(self) -> None:
            self._send_json(405, {"error": "method not allowed"}, cors=False)

        def do_PUT(self) -> None:
            self._send_json(405, {"error": "method not allowed"}, cors=False)

        def do_DELETE(self) -> None:
            self._send_json(405, {"error": "method not allowed"}, cors=False)

    return CallbackHandler


def _make_server(
    queue: EventQueue, extension_id: str, *, port: int = PORT
) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((HOST, port), _make_handler(queue, extension_id))
    server.daemon_threads = True
    return server


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--extension-id", required=True)
    parser.add_argument(
        "--demo-status",
        choices=("READY_FOR_TL_REVIEW", "BLOCKED"),
        help="enqueue a synthetic local event representing PR #200",
    )
    args = parser.parse_args()
    if not _EXTENSION_ID.fullmatch(args.extension_id):
        parser.error("--extension-id must be a 32-character Chromium extension ID")
    token = os.environ.get("CALLBACK_TOKEN", "")
    if not _TOKEN.fullmatch(token):
        parser.error("CALLBACK_TOKEN must contain 32-128 URL-safe characters")

    queue = EventQueue()
    if args.demo_status:
        queue.add(synthetic_event(args.demo_status))
    server = _make_server(queue, args.extension_id)
    print(f"Listening on http://{HOST}:{PORT}; press Ctrl+C to stop.")
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
