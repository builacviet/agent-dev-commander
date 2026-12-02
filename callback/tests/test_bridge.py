from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from callback.bridge import _make_server
from callback.emitter import synthetic_event
from callback.events import EventQueue

EXTENSION_ID = "a" * 32
TOKEN = "t" * 43


@contextmanager
def running_server() -> Iterator[int]:
    queue = EventQueue()
    queue.add(synthetic_event("BLOCKED"))
    server = _make_server(queue, EXTENSION_ID, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def request(
    port: int, method: str = "GET", **headers: str
) -> tuple[int, dict[str, str], bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    connection.putrequest(method, "/v1/events", skip_host=True)
    connection.putheader("Host", "127.0.0.1:8765")
    for name, value in headers.items():
        connection.putheader(name.replace("_", "-"), value)
    connection.endheaders()
    response = connection.getresponse()
    result = response.status, dict(response.getheaders()), response.read()
    connection.close()
    return result


def extension_headers(token: str = TOKEN) -> dict[str, str]:
    return {
        "Origin": f"chrome-extension://{EXTENSION_ID}",
        "Authorization": f"Bearer {token}",
    }


def test_authorized_poll_returns_only_queued_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CALLBACK_TOKEN", TOKEN)
    with running_server() as port:
        status, headers, body = request(port, **extension_headers())

    assert status == 200
    assert (
        headers["Access-Control-Allow-Origin"] == f"chrome-extension://{EXTENSION_ID}"
    )
    payload = json.loads(body)
    assert [item["status"] for item in payload["events"]] == ["BLOCKED"]


def test_rejects_bad_token_wrong_origin_and_non_get(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CALLBACK_TOKEN", TOKEN)
    with running_server() as port:
        assert request(port, **extension_headers("x" * 43))[0] == 401
        assert (
            request(
                port, Origin="https://chatgpt.com", Authorization=f"Bearer {TOKEN}"
            )[0]
            == 403
        )
        assert request(port, "POST", **extension_headers())[0] == 405
