"""Receipt context is taken from the invocation journal, not task prose."""

import json

import pytest
from commander.application.dispatch.evidence import ReadRefusal
from commander.infrastructure.dispatch.receipt_context import receipt_context


@pytest.fixture
def run(tmp_path):
    task, invocation = "TASK", "run-000001"
    directory = tmp_path / task / invocation
    directory.mkdir(parents=True)
    meta = {
        "task": task,
        "invocation": invocation,
        "repository": "org/repo",
        "branch": "codex/task",
        "base": "a" * 40,
        "operation": "start",
    }
    (directory / "invocation.json").write_text(json.dumps(meta))
    (directory / "receipt-pins.json").write_text(
        json.dumps(
            {"page": "11111111-1111-1111-1111-111111111111", "revision": "b" * 64}
        )
    )
    session = "22222222-2222-2222-2222-222222222222"
    (directory / "events.jsonl").write_text(
        json.dumps({"type": "thread.started", "thread_id": session}) + "\n"
    )
    return tmp_path, task, invocation, directory, meta, session


def test_start_context_uses_recorded_thread(run):
    root, task, invocation, _, _, session = run
    context = receipt_context(root, task, invocation)
    assert context == {
        "task": task,
        "repository": "org/repo",
        "branch": "codex/task",
        "approved_base": "a" * 40,
        "session": session,
        "invocation": invocation,
        "page": "11111111-1111-1111-1111-111111111111",
        "revision": "b" * 64,
    }


def test_resume_requires_recorded_same_session(run):
    root, task, invocation, directory, meta, session = run
    meta["operation"] = "resume"
    meta["session"] = session
    (directory / "invocation.json").write_text(json.dumps(meta))
    assert receipt_context(root, task, invocation)["session"] == session
    meta["session"] = "33333333-3333-3333-3333-333333333333"
    (directory / "invocation.json").write_text(json.dumps(meta))
    with pytest.raises(ReadRefusal):
        receipt_context(root, task, invocation)


@pytest.mark.parametrize(
    "damage", ["missing", "duplicate", "partial", "wrong_invocation"]
)
def test_bad_evidence_fails_closed(run, damage):
    root, task, invocation, directory, meta, _session = run
    path = directory / "events.jsonl"
    if damage == "missing":
        path.unlink()
    elif damage == "duplicate":
        path.write_text(path.read_text() * 2)
    elif damage == "partial":
        path.write_text('{"type":')
    else:
        meta["invocation"] = "run-000002"
        (directory / "invocation.json").write_text(json.dumps(meta))
    with pytest.raises(ReadRefusal):
        receipt_context(root, task, invocation)


def test_same_session_correction_uses_new_invocation_with_same_base(run):
    root, task, _, first, meta, session = run
    second = first.parent / "run-000002"
    second.mkdir()
    meta.update(operation="resume", session=session, invocation=second.name)
    (second / "invocation.json").write_text(json.dumps(meta))
    (second / "receipt-pins.json").write_text((first / "receipt-pins.json").read_text())
    (second / "events.jsonl").write_text((first / "events.jsonl").read_text())
    context = receipt_context(root, task, second.name)
    assert context["invocation"] == "run-000002"
    assert context["session"] == session
    assert context["approved_base"] == "a" * 40
