import json
import os
import threading
from http.client import HTTPConnection
from http.server import HTTPServer

import pytest

from scripts import commander_monitor as monitor


@pytest.fixture
def registry(tmp_path):
    root = tmp_path / "registry"
    run = root / "TASK-1" / "run-000001"
    for path in (root, run.parent, run):
        path.mkdir(mode=0o700)

    def write(name, value):
        path = run / name
        path.write_text(json.dumps(value))
        path.chmod(0o600)

    write(
        "invocation.json",
        {
            "task": "TASK-1",
            "invocation": run.name,
            "model": "gpt-6.1-sol",
            "effort": "medium",
            "started_at": "2026-01-01T00:00:00+00:00",
            "prompt": "SECRET_CANARY",
        },
    )
    write("outcome.json", {"exit_code": 0, "ended_at": "2026-01-01T00:01:00+00:00"})
    events = [
        {"type": "turn.started"},
        {
            "type": "item.started",
            "item": {"type": "command_execution", "command": "SECRET_CANARY"},
        },
        {
            "type": "item.completed",
            "item": {
                "type": "command_execution",
                "exit_code": 0,
                "aggregated_output": "SECRET_CANARY",
            },
        },
        {
            "type": "turn.completed",
            "usage": {
                "input_tokens": 100,
                "cached_input_tokens": 80,
                "output_tokens": 10,
                "reasoning_output_tokens": 2,
            },
        },
    ]
    path = run / "events.jsonl"
    path.write_text("".join(json.dumps(event) + "\n" for event in events))
    path.chmod(0o600)
    return root, run


def test_history_and_detail(registry):
    root, run = registry
    assert monitor.history(root)[0]["task"] == "TASK-1"
    data = monitor.detail(root, "TASK-1", run.name)
    assert data["state"] == "Stopped - reconcile"
    assert data["duration_seconds"] == 60
    assert data["tool_starts"] == 1
    assert data["usage"]["uncached_input_tokens"] == 20
    assert data["usage"]["cache_hit_percent"] == 80
    assert "SECRET_CANARY" not in json.dumps(data)
    assert "SECRET_CANARY" not in json.dumps(monitor.history(root))


def test_partial_log_and_live_evidence(registry, monkeypatch):
    root, run = registry
    with (run / "events.jsonl").open("ab") as stream:
        stream.write(b'{"type":')
    (run / "outcome.json").unlink()
    process = run / "process.json"
    process.write_text(json.dumps({"pid": os.getpid(), "starttime": "123"}))
    process.chmod(0o600)
    monkeypatch.setattr(monitor, "process_identity", lambda _: "123")
    data = monitor.detail(root, "TASK-1", run.name)
    assert data["partial"]
    assert data["state"] == "Process active (not reconciled)"
    assert data["usage"]["input_tokens"] is None


def test_truncated_log_is_not_complete_telemetry(registry, monkeypatch):
    root, run = registry
    monkeypatch.setattr(monitor, "LOG_LIMIT", 160)
    data = monitor.detail(root, "TASK-1", run.name)
    assert data["partial"]
    assert data["usage"]["input_tokens"] is None


def test_unsafe_records_and_selections(registry, tmp_path):
    root, run = registry
    with pytest.raises(ValueError):
        monitor.detail(root, "..", run.name)
    target = tmp_path / "secret"
    target.write_text("SECRET_CANARY")
    target.chmod(0o600)
    (run / "events.jsonl").unlink()
    (run / "events.jsonl").symlink_to(target)
    data = monitor.detail(root, "TASK-1", run.name)
    assert data["partial"]
    assert not data["events"]
    (run / "invocation.json").chmod(0o644)
    assert monitor.history(root) == []


def test_http_read_only_and_host_validation(registry):
    root, run = registry
    with HTTPServer(("127.0.0.1", 0), monitor.handler(root)) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=3)

        def request(method, path, headers=None):
            connection.request(method, path, headers=headers or {})
            response = connection.getresponse()
            return response.status, response.read()

        try:
            assert request("GET", "/")[0] == 200
            status, data = request("GET", "/api/history")
            assert status == 200
            assert b"TASK-1" in data and b"SECRET_CANARY" not in data
            assert request("GET", "/api/run?task=TASK-1&run=" + run.name)[0] == 200
            assert request("GET", "/api/run?task=..&run=" + run.name)[0] == 400
            assert request("GET", "/", {"Host": "evil.invalid"})[0] == 403
            assert request("GET", "/", {"Origin": "https://evil.invalid"})[0] == 403
            assert request("GET", "/prompt.txt")[0] == 404
            assert request("POST", "/api/run")[0] == 501
        finally:
            connection.close()
            server.shutdown()
            thread.join(timeout=3)


def test_container_bind_requires_explicit_opt_in():
    assert monitor.bind_address(False) == "127.0.0.1"
    assert monitor.bind_address(True) == "0.0.0.0"


def test_terminal_evidence_wins_over_reused_pid(registry, monkeypatch):
    root, run = registry
    process = run / "process.json"
    process.write_text(json.dumps({"pid": os.getpid(), "starttime": "123"}))
    process.chmod(0o600)
    monkeypatch.setattr(monitor, "process_identity", lambda _: "123")
    assert monitor.detail(root, "TASK-1", run.name)["state"] == "Stopped - reconcile"


def test_remote_entrypoint_requires_private_registry(tmp_path):
    import subprocess
    from pathlib import Path

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    home = tmp_path / "home"
    root = home / ".local" / "state" / "commander-dispatch"
    root.mkdir(parents=True, mode=0o700)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    for name in ("node", "python3", "python", "git", "codex", "desktop-commander"):
        command = fake_bin / name
        command.write_text(
            "#!/bin/sh\necho REMOTE_STARTED\n"
            if name == "desktop-commander"
            else "#!/bin/sh\nexit 0\n"
        )
        command.chmod(0o700)
    env = {
        "HOME": str(home),
        "PATH": str(fake_bin) + ":/usr/bin:/bin",
        "REPO_DIR": str(repo),
    }
    entrypoint = Path(__file__).resolve().parents[1] / "entrypoint.sh"

    def invoke():
        return subprocess.run(
            ["bash", str(entrypoint), "desktop-commander", "remote"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )

    root.chmod(0o755)
    refused = invoke()
    assert refused.returncode != 0
    assert "REMOTE_STARTED" not in refused.stdout
    root.chmod(0o700)
    started = invoke()
    assert started.returncode == 0
    assert "REMOTE_STARTED" in started.stdout
