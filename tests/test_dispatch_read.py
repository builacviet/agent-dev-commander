import ast
import fcntl
import json
import os
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from commander.application.dispatch.evidence import (
    EventEvidence,
    InvocationEvidence,
    InvocationState,
    ReadRefusal,
    TaskEvidence,
    UsageValues,
    WorktreeComparison,
)
from commander.application.dispatch.status import (
    StatusRequest,
    StatusUseCase,
    change_evidence,
    interpret,
)
from commander.application.dispatch.telemetry import summarize_usage
from commander.infrastructure.dispatch.invocation_reader import (
    FileInvocationReader,
    events,
    process_identity,
)
from commander.interfaces.cli.dispatch import status_response

ROOT = Path(__file__).resolve().parents[1]
SESSION = "11111111-1111-1111-1111-111111111111"


def event(kind, *, thread=None, identity=None, usage=None):
    return EventEvidence(kind, thread, identity or kind, usage or UsageValues(), False)


def invocation(**changes):
    return replace(
        InvocationEvidence(
            "run-000001",
            "model",
            "medium",
            None,
            (
                event("thread.started", thread=SESSION),
                event("turn.started"),
                event("item.completed"),
            ),
            False,
        ),
        **changes,
    )


class Reader:
    def __init__(self, runs):
        self.runs = runs
        self.calls = []

    def read_task(self, task):
        self.calls.append(task)
        return TaskEvidence("/private/task", self.runs)


@pytest.mark.parametrize("task", ["", "../task", "a/b", "a" * 102, None, 7])
def test_invalid_task_has_no_reader_effect(task):
    reader = Reader(())
    with pytest.raises(ReadRefusal, match="Invalid task ID"):
        StatusUseCase(reader).execute(StatusRequest(task))
    assert reader.calls == []


def test_status_empty_and_complete_response():
    with pytest.raises(ReadRefusal, match="No invocation evidence"):
        StatusUseCase(Reader(())).execute(StatusRequest("TASK"))
    run = invocation(
        events=(
            *invocation().events,
            event("turn.completed", usage=UsageValues(10, 2, 0, 4, 1)),
        ),
        has_outcome=True,
        exit_code=0,
        worktree=WorktreeComparison(True, False, False, False),
    )
    reader = Reader((run,))
    result = status_response("TASK", StatusUseCase(reader))
    assert reader.calls == ["TASK"]
    assert result == {
        "task": "TASK",
        "state": "STOPPED_RECONCILE",
        "session": SESSION,
        "change_evidence": "changed",
        "exit_code": 0,
        "log_directory": "/private/task",
        "usage": {
            "turns": [
                {
                    "invocation": "run-000001",
                    "model": "model",
                    "effort": "medium",
                    "outcome": "turn.completed",
                    "unknown_fields_present": False,
                    "usage": {
                        "input_tokens": 10,
                        "cached_input_tokens": 2,
                        "cache_write_input_tokens": 0,
                        "output_tokens": 4,
                        "reasoning_output_tokens": 1,
                        "uncached_input_tokens": 8,
                        "cache_hit_percent": 20.0,
                    },
                }
            ],
            "total": {
                "input_tokens": 10,
                "cached_input_tokens": 2,
                "cache_write_input_tokens": 0,
                "output_tokens": 4,
                "reasoning_output_tokens": 1,
                "uncached_input_tokens": 8,
                "cache_hit_percent": 20.0,
            },
            "incomplete_invocations": [],
            "ambiguous_duplicate_records": False,
            "deduplication": "Identical records may be replays or distinct turns; aggregate is unknown when ambiguous",
        },
        "note": "Task completion, publication and CI require independent evidence.",
    }


@pytest.mark.parametrize(
    "changes,expected",
    [
        ({"live": True}, InvocationState.RUNNING),
        ({}, InvocationState.AMBIGUOUS),
        ({"live": True, "malformed": True}, InvocationState.STARTING),
        ({"live": True, "expected_session": "other"}, InvocationState.STARTING),
        (
            {"live": True, "events": (event("thread.started", thread=SESSION),)},
            InvocationState.STARTING,
        ),
        (
            {"live": True, "events": (*invocation().events, event("turn.started"))},
            InvocationState.STARTING,
        ),
        (
            {"live": True, "events": (*invocation().events, event("turn.failed"))},
            InvocationState.STARTING,
        ),
        (
            {
                "has_outcome": True,
                "events": (*invocation().events, event("turn.failed")),
            },
            InvocationState.STOPPED,
        ),
        (
            {
                "has_outcome": True,
                "events": (event("turn.failed"), *invocation().events),
            },
            InvocationState.AMBIGUOUS,
        ),
        (
            {
                "has_outcome": True,
                "events": (
                    *invocation().events,
                    event("turn.failed"),
                    event("turn.completed"),
                ),
            },
            InvocationState.AMBIGUOUS,
        ),
        (
            {
                "live": True,
                "events": (
                    *invocation().events,
                    event("thread.started", thread=SESSION),
                ),
            },
            InvocationState.STARTING,
        ),
    ],
)
def test_state_interpretation(changes, expected):
    assert interpret(invocation(**changes)).state == expected


def test_usage_duplicates_incomplete_and_invalid_relationships():
    run = invocation(
        events=(event("turn.completed", usage=UsageValues(10, 11, None, 2, 3)),)
    )
    result = summarize_usage((run,))
    assert result.total.input_tokens == 10
    assert result.total.cached_input_tokens is None
    assert result.total.reasoning_output_tokens is None
    assert result.total.uncached_input_tokens is None
    duplicate = summarize_usage((run, replace(run, invocation="run-000002")))
    assert duplicate.ambiguous_duplicate_records
    assert len(duplicate.turns) == 1
    assert duplicate.total.input_tokens is None
    incomplete = summarize_usage((run, invocation(invocation="run-000003")))
    assert incomplete.incomplete_invocations == ("run-000003",)
    assert incomplete.total.input_tokens is None


def test_unknown_changes_remain_unknown():
    assert change_evidence(None) == "unknown"
    assert change_evidence(WorktreeComparison(True, True, True, True)) == "unknown"
    assert change_evidence(WorktreeComparison(True, True, False, False)) == "unchanged"
    assert change_evidence(WorktreeComparison(False, True, False, False)) == "unknown"
    assert change_evidence(WorktreeComparison(True, True, None, False)) == "unknown"


@pytest.fixture
def records(tmp_path):
    run = tmp_path / "TASK" / "run-000001"
    run.mkdir(parents=True)
    (run / "invocation.json").write_text(
        json.dumps({"model": "model", "effort": "medium"})
    )
    (run / "events.jsonl").write_text(
        "".join(
            json.dumps(e) + "\n"
            for e in (
                {"type": "thread.started", "thread_id": SESSION},
                {"type": "turn.started"},
                {"type": "item.completed"},
            )
        )
    )
    return FileInvocationReader(tmp_path), run


def test_reader_requires_lock_and_matching_process(records):
    reader, run = records
    identity = process_identity(os.getpid())
    assert identity is not None
    process = run / "process.json"
    process.write_text(json.dumps({"pid": os.getpid(), "starttime": identity}))
    assert not reader.read_task("TASK").invocations[0].live
    with (run.parent / "lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert reader.read_task("TASK").invocations[0].live
        process.write_text(
            json.dumps({"pid": os.getpid(), "starttime": identity + "stale"})
        )
        assert not reader.read_task("TASK").invocations[0].live
    assert process_identity(2**63) is None


def test_reader_missing_malformed_and_partial_records(records):
    reader, run = records
    (run / "events.jsonl").write_bytes(
        b'{"type":"turn.failed"}\ninvalid\n{"type":"turn.completed"}'
    )
    evidence = reader.read_task("TASK").invocations[0]
    assert evidence.malformed
    assert [e.kind for e in evidence.events] == ["turn.failed", "turn.completed"]
    (run / "events.jsonl").unlink()
    assert events(run / "events.jsonl") == ([], True)
    (run / "invocation.json").write_text("[]")
    with pytest.raises(ReadRefusal):
        reader.read_task("TASK")
    with pytest.raises(ReadRefusal, match="Task state unavailable"):
        reader.read_task("missing")


def test_process_stat_zombie_and_parentheses(monkeypatch):
    original = Path.read_text

    def read(path, *args, **kwargs):
        if str(path) == "/proc/123/stat":
            return "123 (name with ) spaces) " + " ".join(["R", *(["0"] * 18), "567"])
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    assert process_identity(123) == "567"
    monkeypatch.setattr(Path, "read_text", lambda _: "123 (zombie) Z")
    assert process_identity(123) is None


def test_installed_layout(tmp_path):
    installed = tmp_path / "installed"
    shutil.copytree(
        ROOT / "commander",
        installed / "commander",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    (installed / "scripts").mkdir()
    for name in ("codex_dispatch.py", "commander_monitor.py"):
        shutil.copy2(ROOT / "scripts" / name, installed / "scripts" / name)
    for args in (
        [sys.executable, str(installed / "scripts/codex_dispatch.py"), "--help"],
        [sys.executable, "-m", "scripts.commander_monitor", "--help"],
    ):
        result = subprocess.run(
            args, cwd=installed, capture_output=True, text=True, check=False
        )
        assert result.returncode == 0, result.stderr
    assert (
        "COPY commander/ /opt/commander-monitor/commander/"
        in (ROOT / "Dockerfile").read_text()
    )
    allowlist = (ROOT / ".dockerignore").read_text().splitlines()
    for source in (ROOT / "commander").rglob("*.py"):
        assert "!" + source.relative_to(ROOT).as_posix() in allowlist


def test_dependency_direction():
    allowed = {
        "application": {"application"},
        "infrastructure": {"application", "infrastructure"},
        "composition": {"application", "infrastructure"},
        "interfaces": {"application", "composition"},
    }
    for path in (ROOT / "commander").rglob("*.py"):
        layer = path.relative_to(ROOT / "commander").parts[0]
        for node in ast.walk(ast.parse(path.read_text())):
            if (
                isinstance(node, ast.ImportFrom)
                and node.module
                and node.module.startswith("commander.")
            ):
                assert node.module.split(".")[1] in allowed[layer], path
    monitor = (ROOT / "scripts/commander_monitor.py").read_text()
    assert "codex_dispatch" not in monitor


def complete_records(run, *, metadata=None, outcome=None, thread=SESSION):
    if metadata is not None:
        (run / "invocation.json").write_text(json.dumps(metadata))
    (run / "events.jsonl").write_text(
        "".join(
            json.dumps(value) + "\n"
            for value in (
                {"type": "thread.started", "thread_id": thread},
                {"type": "turn.started"},
                {"type": "item.completed"},
                {"type": "turn.completed", "usage": {"input_tokens": 10}},
            )
        )
    )
    if outcome is not None:
        (run / "outcome.json").write_text(json.dumps(outcome))


@pytest.mark.parametrize(
    "value", [{"unexpected": 1}, ["unexpected"], 1, True, None, "valid"]
)
def test_adapter_normalizes_labels_and_exit_without_changing_legacy_wire(
    records, value
):
    reader, run = records
    complete_records(
        run, metadata={"model": value, "effort": value}, outcome={"exit_code": value}
    )
    use_case = StatusUseCase(reader)
    result = use_case.execute(StatusRequest("TASK"))
    evidence = reader.read_task("TASK").invocations[0]
    expected_label = value if isinstance(value, str) else None
    expected_exit = value if type(value) is int else None
    assert evidence.model == evidence.effort == expected_label
    assert evidence.exit_code == result.exit_code == expected_exit
    assert result.usage.turns[0].model == expected_label
    assert result.usage.turns[0].effort == expected_label
    typed = status_response("TASK", use_case)
    assert typed["exit_code"] == expected_exit
    assert typed["usage"]["turns"][0]["model"] == expected_label
    legacy = status_response("TASK", use_case, reader.legacy_records)
    assert legacy["state"] == "STOPPED_RECONCILE"
    assert legacy["exit_code"] == value
    assert type(legacy["exit_code"]) is type(value)
    assert legacy["usage"]["turns"][0]["model"] == value
    assert legacy["usage"]["turns"][0]["effort"] == value


@pytest.mark.parametrize(
    "session,expected",
    [
        (SESSION, "STOPPED_RECONCILE"),
        ("different", "AMBIGUOUS_RECONCILE"),
        ({"invalid": 1}, "AMBIGUOUS_RECONCILE"),
        ([SESSION], "AMBIGUOUS_RECONCILE"),
        (True, "AMBIGUOUS_RECONCILE"),
        (1, "AMBIGUOUS_RECONCILE"),
        ({}, "STOPPED_RECONCILE"),
        ([], "STOPPED_RECONCILE"),
        (False, "STOPPED_RECONCILE"),
        (None, "STOPPED_RECONCILE"),
    ],
)
def test_session_translation_preserves_baseline_state(records, session, expected):
    reader, run = records
    complete_records(
        run,
        metadata={"model": "m", "effort": "medium", "session": session},
        outcome={"exit_code": 0},
    )
    evidence = reader.read_task("TASK").invocations[0]
    assert evidence.expected_session == (session if isinstance(session, str) else None)
    assert type(evidence.invalid_expected_session) is bool
    assert evidence.invalid_expected_session == (
        bool(session) and not isinstance(session, str)
    )
    result = status_response("TASK", StatusUseCase(reader), reader.legacy_records)
    assert result["state"] == expected
    assert result["session"] == (SESSION if expected == "STOPPED_RECONCILE" else None)
    # Invalid truthy authority must not become a matching live session after normalization.
    if evidence.invalid_expected_session:
        assert (
            interpret(replace(evidence, live=True, events=evidence.events[:-1])).state
            == InvocationState.STARTING
        )


@pytest.mark.parametrize(
    "thread", [{"invalid": 1}, [SESSION], 1, True, None, "not-a-session"]
)
def test_invalid_thread_is_typed_and_never_running(records, thread):
    reader, run = records
    complete_records(run, outcome={"exit_code": 0}, thread=thread)
    evidence = reader.read_task("TASK").invocations[0]
    assert evidence.events[0].thread == (thread if isinstance(thread, str) else None)
    assert (
        interpret(replace(evidence, live=True, events=evidence.events[:-1])).state
        == InvocationState.STARTING
    )
    result = status_response("TASK", StatusUseCase(reader), reader.legacy_records)
    assert result["state"] == "AMBIGUOUS_RECONCILE"
    assert result["session"] is None


@pytest.mark.parametrize(
    "outcome,state",
    [
        (None, "AMBIGUOUS_RECONCILE"),
        ({}, "AMBIGUOUS_RECONCILE"),
        ({"ended_at": "synthetic"}, "STOPPED_RECONCILE"),
        ({"exit_code": None}, "STOPPED_RECONCILE"),
    ],
)
def test_missing_exit_and_outcome_preserve_baseline(records, outcome, state):
    reader, run = records
    complete_records(run, outcome=outcome)
    evidence = reader.read_task("TASK").invocations[0]
    assert evidence.exit_code is None
    result = status_response("TASK", StatusUseCase(reader), reader.legacy_records)
    assert result["state"] == state
    assert result["exit_code"] is None


@pytest.mark.parametrize("record", ["outcome.json", "invocation.json"])
@pytest.mark.parametrize("content", ["[]", "null", "invalid"])
def test_invalid_record_shape_keeps_original_refusal(records, record, content):
    reader, run = records
    (run / record).write_text(content)
    with pytest.raises(ReadRefusal, match="record"):
        status_response("TASK", StatusUseCase(reader), reader.legacy_records)


@pytest.mark.parametrize("missing", ["model", "effort"])
def test_missing_label_stays_unknown_in_application_and_legacy_key_error(
    records, missing
):
    reader, run = records
    meta = {"model": "m", "effort": "medium"}
    del meta[missing]
    complete_records(run, metadata=meta, outcome={"exit_code": 0})
    result = StatusUseCase(reader).execute(StatusRequest("TASK"))
    assert getattr(result.usage.turns[0], missing) is None
    # The approved baseline indexes these keys only when emitting a terminal turn.
    # Keep that failure at the CLI compatibility boundary instead of redesigning it.
    with pytest.raises(KeyError, match=missing):
        status_response("TASK", StatusUseCase(reader), reader.legacy_records)
    (run / "events.jsonl").write_text('{"type":"turn.started"}\n')
    response = status_response("TASK", StatusUseCase(reader), reader.legacy_records)
    assert response["usage"]["turns"] == []


def test_missing_thread_and_metadata_values_are_unknown(records):
    reader, run = records
    (run / "invocation.json").write_text("{}")
    (run / "events.jsonl").write_text(
        '{"type":"thread.started"}\n{"type":"turn.started"}\n'
    )
    evidence = reader.read_task("TASK").invocations[0]
    assert evidence.model is evidence.effort is evidence.expected_session is None
    assert evidence.events[0].thread is None
    result = status_response("TASK", StatusUseCase(reader), reader.legacy_records)
    assert result["state"] == "AMBIGUOUS_RECONCILE"
    assert result["session"] is result["exit_code"] is None


def test_nonterminal_payload_is_not_serialized_and_terminal_identity_is_exact(
    monkeypatch,
):
    from commander.infrastructure.dispatch import invocation_reader as adapter

    original = adapter.json.dumps
    calls = []

    def dumps(value, *args, **kwargs):
        calls.append(value)
        return original(value, *args, **kwargs)

    monkeypatch.setattr(adapter.json, "dumps", dumps)
    item = adapter.event_evidence(
        {
            "type": "item.completed",
            "item": {"text": "x" * 20000},
            "usage": {"input_tokens": 100},
            "thread_id": {"bad": 1},
        }
    )
    assert calls == []
    assert item.thread is item.fingerprint is None
    assert item.usage == UsageValues()
    first = {
        "type": "turn.completed",
        "usage": {"input_tokens": 10, "extra": 1},
        "detail": "a",
    }
    reordered = {
        "detail": "a",
        "usage": {"extra": 1, "input_tokens": 10},
        "type": "turn.completed",
    }
    a, b = adapter.event_evidence(first), adapter.event_evidence(reordered)
    assert a.fingerprint == b.fingerprint
    assert a.unknown_usage_fields
    duplicate = summarize_usage((invocation(events=(item, a, b)),))
    assert len(duplicate.turns) == 1
    assert duplicate.ambiguous_duplicate_records
    assert duplicate.total.input_tokens is None
    distinct = adapter.event_evidence({**first, "detail": "b"})
    totals = summarize_usage((invocation(events=(a, distinct)),))
    assert not totals.ambiguous_duplicate_records
    assert totals.total.input_tokens == 20
