import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
from dataclasses import asdict
from http.client import HTTPConnection
from http.server import HTTPServer
from pathlib import Path

import pytest

from commander.application.monitor.queries import DetailRequest
from commander.composition.monitor_deps import monitor_queries
from commander.infrastructure.monitor import reader
from commander.interfaces.monitor.http import ASSETS, CSP_HASH, handler

pytest_plugins = ("test_commander_monitor",)

ROOT = Path(__file__).resolve().parents[1]


def test_safe_evidence_excludes_raw_payload_and_preserves_terminal_equality(registry):
    root, run = registry
    secret = "ghp_" + "X" * 36
    events = [
        {"type": "thread.started", "thread_id": secret},
        {"type": secret},
        {
            "type": "item.completed",
            "item": {"id": secret, "type": "reasoning", "text": secret},
        },
        {
            "type": "item.completed",
            "item": {"id": secret, "type": "mcp_tool_call", "arguments": secret},
        },
        {
            "type": "item.completed",
            "item": {"id": secret, "type": "agent_message", "text": secret},
        },
        {"type": "turn.completed", "detail": secret, "usage": {"input_tokens": 10}},
    ]
    events.append(events[-1])
    (run / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    adapter = reader.BoundedMonitorReader(root)
    safe = adapter.read_detail(DetailRequest("TASK-1", run.name, True))
    assert secret not in repr(safe)
    assert "[redacted]" in repr(safe)
    assert (
        safe.events[-1].telemetry.fingerprint == safe.events[-2].telemetry.fingerprint
    )
    assert (
        monitor_queries(root)
        .detail.execute(DetailRequest("TASK-1", run.name))
        .usage.input_tokens
        is None
    )


@pytest.mark.parametrize(
    "unsafe", ["symlink", "hardlink", "public", "fifo", "owner", "oversize"]
)
def test_unsafe_invocation_is_refused(registry, tmp_path, monkeypatch, unsafe):
    root, run = registry
    path = run / "invocation.json"
    if unsafe == "symlink":
        target = tmp_path / "target"
        path.rename(target)
        path.symlink_to(target)
    elif unsafe == "hardlink":
        os.link(path, tmp_path / "link")
    elif unsafe == "public":
        path.chmod(0o644)
    elif unsafe == "fifo":
        path.unlink()
        os.mkfifo(path, mode=0o600)
    elif unsafe == "owner":
        monkeypatch.setattr(reader.os, "getuid", lambda: -1)
    else:
        path.write_bytes(b" " * (reader.RECORD_LIMIT + 1))
    assert reader.BoundedMonitorReader(root).read_history() == ()
    with pytest.raises((OSError, ValueError)):
        reader.BoundedMonitorReader(root).read_detail(DetailRequest("TASK-1", run.name))


def test_reads_are_bounded_and_never_create_locks_or_read_private_inputs(
    registry, monkeypatch
):
    root, run = registry
    (run / "events.jsonl").write_bytes(
        b"x" * reader.LOG_LIMIT + b'\n{"type":"turn.completed"}\n'
    )
    for name in ("prompt.txt", "stderr.log"):
        (run / name).write_text("PRIVATE_INPUT_CANARY")
    (run / "final.txt").write_text("z" * reader.RECORD_LIMIT + "\nEND")
    (run / "final.txt").chmod(0o600)
    before = {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    calls = []
    original = reader.os.open

    def opened(path, flags, *args, **kwargs):
        calls.append((Path(path).name, flags))
        return original(path, flags, *args, **kwargs)

    monkeypatch.setattr(reader.os, "open", opened)
    evidence = reader.BoundedMonitorReader(root).read_detail(
        DetailRequest("TASK-1", run.name)
    )
    assert evidence.partial
    assert len(evidence.events) == 1
    assert evidence.final == ""
    assert "final.txt" not in [name for name, _ in calls]
    evidence = reader.BoundedMonitorReader(root).read_detail(
        DetailRequest("TASK-1", run.name, True)
    )
    assert evidence.final == "… [earlier final text omitted]\nEND"
    assert all(
        name
        in {
            "invocation.json",
            "events.jsonl",
            "outcome.json",
            "process.json",
            "final.txt",
            "ci-handoff-observation.json",
        }
        for name, _ in calls
    )
    assert all(
        flags == os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK for _, flags in calls
    )
    assert {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()} == before
    assert not (run.parent / "lock").exists()
    assert "PRIVATE_INPUT_CANARY" not in repr(asdict(evidence))


def test_fixed_assets_security_and_request_refusals(registry):
    root, _ = registry
    with HTTPServer(("127.0.0.1", 0), handler(monitor_queries(root))) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=3)

        def get(path, headers=None, method="GET"):
            connection.request(
                method,
                path,
                headers=headers or {"Host": f"127.0.0.1:{server.server_port}"},
            )
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()

        try:
            for path, (body, content_type) in ASSETS.items():
                status, headers, actual = get(path)
                assert (status, actual) == (200, body)
                assert headers["Content-Type"] == content_type
                assert headers["Content-Length"] == str(len(body))
                assert headers["Cache-Control"] == "no-store"
                assert headers["X-Content-Type-Options"] == "nosniff"
                csp = headers["Content-Security-Policy"]
                assert f"script-src 'sha256-{CSP_HASH}'" in csp
                assert "style-src 'self'" in csp and "frame-ancestors 'none'" in csp
                assert "unsafe-inline" not in csp and "unsafe-eval" not in csp
                assert get(path, {"Host": "evil.invalid"})[0] == 403
                assert get(path, {"Origin": "null"})[0] == 403
                assert (
                    get(path, {"Origin": f"http://127.0.0.1:{server.server_port}"})[0]
                    == 200
                )
                assert get(path + "?x=1")[0] == 404
                assert get(path, method="POST")[0] == 501
            for path in (
                "/index.html",
                "/static/monitor.js",
                "/../monitor.js",
                "/%2e%2e/monitor.js",
                "/monitor.js/",
                "/prompt.txt",
            ):
                assert get(path)[0] == 404
            for path in (
                "/monitor.js#fragment",
                "http://evil.invalid/monitor.js",
                "/api/run?task=TASK-1&task=TASK-1&run=run-000001",
                "/api/run?task=TASK-1&run=../run-000001",
            ):
                assert get(path)[0] == 400
        finally:
            connection.close()
            server.shutdown()
            thread.join(timeout=3)


def test_task_ui_assets_and_integrity():
    # Pin task UI assets and retain the CSP/SRI consistency assertions.
    assert (
        hashlib.sha256(ASSETS["/monitor.js"][0]).hexdigest()
        == "68d0e249ed13b3993e26accd5996b28abf301a813a4638735e1f38813b5f4c2d"
    )
    assert (
        hashlib.sha256(ASSETS["/monitor.css"][0]).hexdigest()
        == "3273566825236ade6ebe8fa73a891c0cc84b2b3f16d04dac85ae448c569fcf3f"
    )
    html = ASSETS["/"][0].decode()
    assert f'integrity="sha256-{CSP_HASH}"' in html
    assert (
        CSP_HASH
        == base64.b64encode(hashlib.sha256(ASSETS["/monitor.js"][0]).digest()).decode()
    )
    assert '<link rel="stylesheet" href="/monitor.css">' in html
    assert '<script src="/monitor.js"' in html
    assert "<style>" not in html and "<script>" not in html


def test_installed_static_assets_and_standalone_launcher(tmp_path):
    installed = tmp_path / "installed"
    shutil.copytree(
        ROOT / "commander",
        installed / "commander",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    (installed / "scripts").mkdir()
    shutil.copy2(
        ROOT / "scripts/commander_monitor.py",
        installed / "scripts/commander_monitor.py",
    )
    env = {"PATH": os.environ["PATH"], "PYTHONDONTWRITEBYTECODE": "1"}
    commands = (
        [sys.executable, str(installed / "scripts/commander_monitor.py"), "--help"],
        [
            sys.executable,
            "-c",
            "from commander.interfaces.monitor.http import ASSETS; assert set(ASSETS) == {'/', '/monitor.js', '/monitor.css'}; assert all(body for body, _ in ASSETS.values())",
        ],
    )
    for command in commands:
        result = subprocess.run(
            command,
            cwd=installed,
            env=env,
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert result.returncode == 0, result.stderr
    allowlist = (ROOT / ".dockerignore").read_text().splitlines()
    for path in (ROOT / "commander/interfaces/monitor/static").iterdir():
        assert "!" + path.relative_to(ROOT).as_posix() in allowlist


def test_surrogate_item_identity_is_safe_and_still_deduplicates():
    events = [
        reader.normalize_event(
            {
                "type": kind,
                "item": {
                    "type": "agent_message",
                    "id": "\ud800",
                    "text": text,
                },
            }
        )
        for kind, text in (("item.started", "Before"), ("item.completed", "After"))
    ]
    from commander.application.monitor.queries import activity_rows

    assert [row.text for row in activity_rows(tuple(events))] == ["After"]
