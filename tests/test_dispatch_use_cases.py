"""Application lifecycle checks use memory records and fake processes only."""

import hashlib
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest

from commander.application.dispatch import DispatchUseCase
from commander.application.dispatch_contracts import (
    DispatchRequest,
    InvocationEvidence,
    Refusal,
)
from commander.application.state import StateQueries, interpret

SESSION = "11111111-1111-1111-1111-111111111111"
WORKTREE = Path("/task")
ROOT = Path("/registry")


class MemoryState:
    def __init__(self, request):
        self.prompt = "approved work"
        self.records = {}
        self.invocations = []
        self.locked = False
        self.calls = []
        self.request = request
        self.auth = {
            **vars(request),
            "operation": request.command,
            "reviewer": "auto_review",
            "approved": True,
            "prompt_sha256": hashlib.sha256(self.prompt.encode()).hexdigest(),
        }

    def resolve_worktree(self, value):
        return WORKTREE

    def read_json(self, path):
        return self.auth if path == Path("auth") else self.records[path]

    def read_bytes(self, path):
        return self.prompt.encode()

    def read_prompt(self, path):
        return self.prompt

    def state_root(self, worktree):
        return ROOT

    def prepare_task(self, root, task):
        return root / task

    @contextmanager
    def registry_lock(self, root):
        yield self

    @contextmanager
    def task_lock(self, task_dir):
        self.locked = True
        try:
            yield self
        finally:
            self.locked = False

    def other_invocations(self, root, task_dir):
        return []

    def runs(self, task_dir, *, directories_only=False):
        return list(self.invocations)

    def prepare_run(self, run, prompt):
        assert self.locked
        self.invocations.append(run)
        self.calls.append("prepare")

    def atomic(self, path, value):
        assert self.locked
        self.records[path] = value
        self.calls.append(path.name)

    @contextmanager
    def launch(self, request, prompt, run, worktree):
        assert self.locked and worktree == WORKTREE
        assert run / "invocation.json" in self.records
        self.calls.append("launch")
        yield self

    pid = 42

    def wait(self):
        assert self.locked
        self.calls.append("wait")
        return 0

    def outcome(self, run):
        return self.records.get(run / "outcome.json")

    def events(self, path):
        return [
            {"type": "thread.started", "thread_id": SESSION},
            {"type": "turn.started"},
            {"type": "turn.completed"},
        ], False

    def evidence(self, run):
        assert not self.locked, (
            "liveness must only be probed after releasing execution locks"
        )
        events, malformed = self.events(run / "events.jsonl")
        return InvocationEvidence(
            self.records[run / "invocation.json"],
            events,
            malformed,
            self.outcome(run),
            False,
        )


class FakeRuntime:
    def git(self, path, *args):
        return {
            ("rev-parse", "--show-toplevel"): str(WORKTREE),
            ("branch", "--show-current"): "codex/task",
            ("remote", "get-url", "origin"): "https://github.com/test/repo.git",
            (
                "worktree",
                "list",
                "--porcelain",
            ): "worktree /main\nbranch refs/heads/main\n\nworktree /task\nbranch refs/heads/codex/task\n",
            ("status", "--porcelain"): "",
            ("status", "--porcelain", "--untracked-files=all"): "",
            ("rev-parse", "HEAD"): "a" * 40,
            ("merge-base", "--is-ancestor", "a" * 40, "HEAD"): "",
        }[args]

    def version(self):
        return "codex-cli 0.161.0"

    def now(self):
        return "2026-12-03T00:00:00+00:00"

    def operator_uid(self):
        return 1000

    def codex_path(self):
        return "/bin/codex"

    def process_identity(self, pid):
        return "123"


@pytest.fixture
def dispatch():
    request = DispatchRequest(
        "start",
        "TASK",
        "test/repo",
        "a" * 40,
        "codex/task",
        str(WORKTREE),
        "gpt-example",
        "medium",
        "prompt",
        "auth",
        "false",
    )
    state = MemoryState(request)
    runtime = FakeRuntime()
    queries = StateQueries(state, None, runtime)
    return DispatchUseCase(state, runtime, queries), state, request


def test_start_and_restart_resume_preserve_records_and_order(dispatch):
    use_case, state, request = dispatch
    result = use_case.execute(request)
    assert result.exit_code == 0
    assert result.payload["state"] == "STOPPED_RECONCILE"
    assert state.calls == [
        "prepare",
        "invocation.json",
        "launch",
        "process.json",
        "wait",
        "outcome.json",
    ]
    original = dict(state.records)
    request = replace(request, command="resume", session=SESSION)
    state.auth.update(
        operation="resume", session=SESSION, prior_invocation="run-000001"
    )
    # A fresh use case reconciles the same durable records before a second launch.
    runtime = FakeRuntime()
    restarted = DispatchUseCase(state, runtime, StateQueries(state, None, runtime))
    assert restarted.execute(request).exit_code == 0
    assert all(state.records[path] == value for path, value in original.items())
    with pytest.raises(Refusal, match="stale or already consumed"):
        restarted.execute(request)
    assert len(state.invocations) == 2
    assert not state.locked


@pytest.mark.parametrize(
    "field",
    [
        "task",
        "repository",
        "base",
        "branch",
        "worktree",
        "model",
        "effort",
        "network",
        "reviewer",
        "operation",
        "prompt_sha256",
        "approved",
    ],
)
def test_authorization_mismatch_precedes_all_effects(dispatch, field):
    use_case, state, request = dispatch
    state.auth[field] = "mismatch"
    with pytest.raises(Refusal, match="Authorization record does not match"):
        use_case.execute(request)
    assert not state.calls


@pytest.mark.parametrize("prompt", ["", "-flag", "nul\x00text"])
def test_invalid_prompt_is_not_launched(dispatch, prompt):
    use_case, state, request = dispatch
    state.prompt = prompt
    state.auth["prompt_sha256"] = hashlib.sha256(prompt.encode()).hexdigest()
    with pytest.raises(Refusal, match="Invalid prompt"):
        use_case.execute(request)
    assert not state.calls


@pytest.mark.parametrize(
    "live,malformed,outcome,expected",
    [
        (True, False, None, "RUNNING"),
        (True, True, None, "STARTING_OR_AMBIGUOUS"),
        (False, False, None, "AMBIGUOUS_RECONCILE"),
        (False, False, {"exit_code": 0}, "STOPPED_RECONCILE"),
    ],
)
def test_state_interpretation_requires_liveness_and_complete_evidence(
    live, malformed, outcome, expected
):
    events = [
        {"type": "thread.started", "thread_id": SESSION},
        {"type": "turn.started"},
        {"type": "item.started"},
    ]
    if outcome:
        events.append({"type": "turn.completed"})
    assert (
        interpret(InvocationEvidence({}, events, malformed, outcome, live))["state"]
        == expected
    )


def test_version_mismatch_prevents_run_creation(dispatch):
    use_case, state, request = dispatch
    use_case.runtime.version = lambda: "codex-cli unexpected"
    with pytest.raises(Refusal, match="Codex CLI version unavailable or mismatched"):
        use_case.execute(request)
    assert not state.calls
    assert not state.locked


@pytest.mark.parametrize(
    "damage", ["outcome", "session", "assignment", "malformed", "order"]
)
def test_resume_reconciliation_failure_prevents_second_launch(dispatch, damage):
    use_case, state, request = dispatch
    use_case.execute(request)
    run = state.invocations[0]
    state.auth.update(operation="resume", session=SESSION, prior_invocation=run.name)
    events, _ = state.events(run / "events.jsonl")
    if damage == "outcome":
        del state.records[run / "outcome.json"]
    elif damage == "session":
        events[0]["thread_id"] = "22222222-2222-2222-2222-222222222222"
    elif damage == "assignment":
        state.records[run / "invocation.json"]["base"] = "b" * 40
    elif damage == "order":
        events.reverse()
    state.events = lambda _: (events, damage == "malformed")
    before = list(state.calls)
    with pytest.raises(Refusal, match="manual reconciliation"):
        use_case.execute(replace(request, command="resume", session=SESSION))
    assert state.calls == before
    assert not state.locked
