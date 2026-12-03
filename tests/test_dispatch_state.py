"""Registry adapter durability and lock/process evidence at disposable I/O boundaries."""

import json

import pytest

from commander.application.dispatch_contracts import Refusal
from commander.infrastructure import dispatch_state
from commander.infrastructure.dispatch_state import DispatchState, atomic


def test_atomic_failure_preserves_previous_record_and_refuses_uncertain_retry(
    tmp_path, monkeypatch
):
    path = tmp_path / "outcome.json"
    atomic(path, {"exit_code": 1})

    def fail_replace(source, destination):
        raise OSError("simulated interruption before replace")

    monkeypatch.setattr(dispatch_state.os, "replace", fail_replace)
    with pytest.raises(OSError):
        atomic(path, {"exit_code": 0})
    assert json.loads(path.read_text()) == {"exit_code": 1}
    with pytest.raises(FileExistsError):
        atomic(path, {"exit_code": 0})


@pytest.mark.parametrize(
    "current_starttime,expected_live", [("123", True), ("456", False), (None, False)]
)
def test_lock_and_matching_process_identity_are_both_required(
    tmp_path, monkeypatch, current_starttime, expected_live
):
    state = DispatchState()
    task = tmp_path / "TASK"
    run = task / "run-000001"
    run.mkdir(parents=True)
    atomic(run / "invocation.json", {"task": "TASK"})
    atomic(run / "process.json", {"pid": 42, "starttime": "123"})
    (run / "events.jsonl").write_text("")
    monkeypatch.setattr(dispatch_state, "process_identity", lambda _: current_starttime)
    assert not state.evidence(run).live
    with state.registry_lock(tmp_path) as registry, registry.task_lock(task):
        assert state.evidence(run).live is expected_live
        with (
            pytest.raises(Refusal, match="Another task invocation is active"),
            state.registry_lock(tmp_path),
        ):
            pytest.fail("registry lock must be exclusive")
    assert not state.evidence(run).live


def test_registry_rejects_symlink_invocation_evidence(tmp_path):
    task = tmp_path / "TASK"
    other = tmp_path / "OTHER"
    task.mkdir()
    other.mkdir()
    (other / "run-000001").symlink_to(task, target_is_directory=True)
    with pytest.raises(Refusal, match="Invalid registry evidence"):
        DispatchState().other_invocations(tmp_path, task)


def test_events_preserve_malformed_and_missing_evidence(tmp_path):
    state = DispatchState()
    missing = tmp_path / "events.jsonl"
    assert state.events(missing) == ([], True)
    missing.write_bytes(b'{"type":"turn.completed"}\ninvalid\n{"type":')
    assert state.events(missing) == ([{"type": "turn.completed"}], True)
    assert not list(tmp_path.glob("*.tmp"))
