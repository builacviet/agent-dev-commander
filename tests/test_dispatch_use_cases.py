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
    WorktreeRegistration,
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
    def checkout_root(self, worktree):
        return str(WORKTREE)

    def checkout_branch(self, worktree):
        return "codex/task"

    def matches_repository(self, worktree, repository):
        return repository == "test/repo"

    def registration(self, worktree, branch):
        return WorktreeRegistration(True, True)

    def has_changes(self, worktree, *, all_untracked=False):
        return False

    def head(self, worktree):
        return "a" * 40

    def verify_ancestry(self, worktree, base):
        assert worktree == WORKTREE and base == "a" * 40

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


@pytest.mark.parametrize(
    "method,evidence,message",
    [
        ("checkout_root", "/other", "Worktree mismatch"),
        ("checkout_branch", "codex/other", "Branch mismatch"),
        ("matches_repository", False, "Repository mismatch"),
        (
            "registration",
            WorktreeRegistration(False, False),
            "Dedicated worktree not registered",
        ),
        (
            "registration",
            WorktreeRegistration(True, False),
            "Dedicated worktree required",
        ),
        ("has_changes", True, "Start requires a clean worktree"),
        ("head", "b" * 40, "Start requires exact base HEAD"),
    ],
)
def test_semantic_assignment_evidence_refuses_before_effects(
    dispatch, monkeypatch, method, evidence, message
):
    use_case, state, request = dispatch
    monkeypatch.setattr(use_case.runtime, method, lambda *args, **kwargs: evidence)
    with pytest.raises(Refusal, match=message):
        use_case.execute(request)
    assert not state.calls


def test_assignment_checks_keep_order_and_resume_allows_changed_descendant(
    dispatch, monkeypatch
):
    use_case, state, request = dispatch
    calls = []
    methods = [
        "checkout_root",
        "checkout_branch",
        "matches_repository",
        "registration",
        "has_changes",
        "head",
        "verify_ancestry",
    ]
    for name in methods:
        original = getattr(use_case.runtime, name)

        def trace(*args, _name=name, _original=original, **kwargs):
            calls.append(_name)
            return _original(*args, **kwargs)

        monkeypatch.setattr(use_case.runtime, name, trace)
    use_case.validate(request)
    assert calls == methods
    calls.clear()
    state.auth.update(
        operation="resume", session=SESSION, prior_invocation="run-000001"
    )
    # Resume requires ancestry, but does not require the clean exact starting HEAD.
    monkeypatch.setattr(
        use_case.runtime,
        "has_changes",
        lambda *args, **kwargs: pytest.fail("resume cleanliness check"),
    )
    monkeypatch.setattr(
        use_case.runtime, "head", lambda *args: pytest.fail("resume exact HEAD check")
    )
    use_case.validate(replace(request, command="resume", session=SESSION))
    assert calls == [*methods[:4], "verify_ancestry"]


def test_failed_ancestry_refuses_but_unavailable_snapshot_remains_unknown(
    dispatch, monkeypatch
):
    use_case, state, request = dispatch

    def fail(*args, **kwargs):
        raise Refusal("Git verification failed")

    monkeypatch.setattr(use_case.runtime, "verify_ancestry", fail)
    with pytest.raises(Refusal, match="Git verification failed"):
        use_case.execute(request)
    assert not state.calls
    monkeypatch.setattr(use_case.runtime, "has_changes", fail)
    assert use_case.worktree_evidence(WORKTREE) == {"head": None, "dirty": None}
