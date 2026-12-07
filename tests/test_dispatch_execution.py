import hashlib
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import Mock

import pytest
from commander.application.dispatch.evidence import ReadRefusal
from commander.application.dispatch.execution import (
    ExecutionResources,
    ExecutionResult,
    PriorInvocation,
    ResumeUseCase,
    StartUseCase,
)
from commander.application.dispatch.preflight import (
    AssignmentBinding,
    ResumeAssignment,
    StartAssignment,
    VerifiedAssignment,
)
from commander.infrastructure.dispatch import execution as adapter


@pytest.fixture
def lifecycle():
    trace = []
    binding = AssignmentBinding(
        "TASK",
        "test/repo",
        "a" * 40,
        "codex/task",
        "/work",
        "model",
        "medium",
        "false",
        "auto_review",
        "start",
        hashlib.sha256(b"prompt").hexdigest(),
    )
    verified = VerifiedAssignment(binding)
    preflight = Mock()
    preflight.execute.side_effect = lambda _: trace.append("preflight") or verified
    store, runner = Mock(), Mock()
    store.history.side_effect = lambda: trace.append("history") or ()
    store.create.side_effect = lambda *args: trace.append("create")
    store.finish.side_effect = lambda rc: trace.append(("finish", rc))
    result = ExecutionResult("TASK", "STOPPED_RECONCILE", "unchanged", "/logs", 0)
    store.result.side_effect = lambda *args: trace.append("result") or result
    runner.version.side_effect = lambda: (
        trace.append("version") or (0, "codex-cli 0.174.0")
    )
    runner.prompt.side_effect = lambda _: trace.append("prompt") or "prompt"
    runner.run.side_effect = lambda *args: trace.append("run") or 0

    @contextmanager
    def acquire(_):
        trace.append("acquire")
        try:
            yield ExecutionResources(store, runner)
        finally:
            trace.append("release")

    scope = Mock(acquire=acquire)
    request = StartAssignment(
        "TASK",
        "test/repo",
        "a" * 40,
        "codex/task",
        "/work",
        "model",
        "medium",
        "false",
        "/prompt",
        "/auth",
    )
    return trace, preflight, scope, store, runner, request, verified


def test_execution_order_and_post_release_result(lifecycle):
    trace, preflight, scope, store, runner, request, _ = lifecycle
    result = StartUseCase(preflight, scope).execute(request)
    assert result.exit_code == 0
    assert trace == [
        "preflight",
        "acquire",
        "history",
        "version",
        "prompt",
        "create",
        "run",
        ("finish", 0),
        "release",
        "result",
    ]
    runner.run.assert_called_once()
    store.finish.assert_called_once_with(0)


@pytest.mark.parametrize("invalid_input", [None, {}, "start", 42])
@pytest.mark.parametrize("use_case", [StartUseCase, ResumeUseCase])
def test_wrong_direct_input_has_no_effect(lifecycle, invalid_input, use_case):
    trace, preflight, scope, *_ = lifecycle
    with pytest.raises(ReadRefusal):
        use_case(preflight, scope).execute(invalid_input)
    assert trace == []


def test_preflight_denial_never_acquires_resources(lifecycle):
    trace, preflight, scope, _, _, request, _ = lifecycle
    preflight.execute.side_effect = ReadRefusal("denied")
    with pytest.raises(ReadRefusal, match="denied"):
        StartUseCase(preflight, scope).execute(request)
    assert trace == []


@pytest.mark.parametrize("stage", ["create", "run", "finish"])
def test_failure_releases_without_post_release_success(lifecycle, stage):
    trace, preflight, scope, store, runner, request, _ = lifecycle
    target = runner if stage == "run" else store
    getattr(target, stage).side_effect = OSError("synthetic failure")
    with pytest.raises(OSError):
        StartUseCase(preflight, scope).execute(request)
    assert trace[-1] == "release"
    store.result.assert_not_called()
    if stage == "create":
        runner.run.assert_not_called()
    if stage != "finish":
        store.finish.assert_not_called()


@pytest.mark.parametrize("prompt", ["", " ", "-option", "bad\0prompt", "changed"])
def test_under_lock_prompt_recheck_prevents_journal_and_launch(lifecycle, prompt):
    trace, preflight, scope, store, runner, request, _ = lifecycle
    runner.prompt.side_effect = None
    runner.prompt.return_value = prompt
    with pytest.raises(ReadRefusal, match="Invalid prompt"):
        StartUseCase(preflight, scope).execute(request)
    store.create.assert_not_called()
    runner.run.assert_not_called()
    assert trace[-1] == "release"


@pytest.mark.parametrize(
    "changes",
    [
        {"malformed": True},
        {"has_outcome": False},
        {"binding_matches": False},
        {"threads_match": ()},
        {"threads_match": (True, True)},
        {"threads_match": (False,)},
        {"event_kinds": ("turn.started", "thread.started", "turn.completed")},
        {"event_kinds": ("thread.started", "turn.completed", "turn.started")},
        {"event_kinds": ("thread.started", "turn.started")},
        {
            "event_kinds": (
                "thread.started",
                "turn.started",
                "turn.completed",
                "turn.failed",
            )
        },
    ],
)
def test_resume_checks_every_prior_before_version_or_launch(lifecycle, changes):
    trace, preflight, scope, store, runner, request, verified = lifecycle
    session = "11111111-1111-1111-1111-111111111111"
    preflight.execute.side_effect = None
    preflight.execute.return_value = replace(
        verified, session=session, prior_invocation="second"
    )
    store.history.side_effect = None
    store.history.return_value = ("first", "second")
    good = PriorInvocation(
        "first",
        False,
        True,
        True,
        ("thread.started", "turn.started", "turn.completed"),
        (True,),
    )
    store.previous.side_effect = [good, replace(good, **changes)]
    with pytest.raises(ReadRefusal, match="manual reconciliation"):
        ResumeUseCase(preflight, scope).execute(
            ResumeAssignment(**vars(request), session=session)
        )
    assert store.previous.call_count == 2
    runner.version.assert_not_called()
    store.create.assert_not_called()
    assert trace[-1] == "release"


@pytest.mark.parametrize(
    "runs,session,prior,message",
    [
        (("first",), None, None, "already has invocation"),
        ((), "session", "first", "No existing session"),
        (("first", "second"), "session", "first", "stale or already consumed"),
    ],
)
def test_duplicate_and_stale_evidence_never_launch(
    lifecycle, runs, session, prior, message
):
    _, preflight, scope, store, runner, request, verified = lifecycle
    preflight.execute.side_effect = None
    preflight.execute.return_value = replace(
        verified, session=session, prior_invocation=prior
    )
    store.history.side_effect = None
    store.history.return_value = runs
    if session:
        request = ResumeAssignment(**vars(request), session=session)
    use_case = ResumeUseCase if session else StartUseCase
    with pytest.raises(ReadRefusal, match=message):
        use_case(preflight, scope).execute(request)
    runner.version.assert_not_called()
    store.create.assert_not_called()


def test_atomic_replace_failure_retains_original_and_exclusive_temp(
    tmp_path, monkeypatch
):
    path = tmp_path / "record.json"
    path.write_text('{"old": true}')
    monkeypatch.setattr(adapter.os, "replace", Mock(side_effect=OSError("crash")))
    with pytest.raises(OSError):
        adapter.atomic(path, {"new": True})
    assert path.read_text() == '{"old": true}'
    assert path.with_suffix(".tmp").read_text() == '{"new": true}'
    with pytest.raises(FileExistsError):
        adapter.atomic(path, {"retry": True})


def test_atomic_sync_order(tmp_path, monkeypatch):
    trace = []
    original_replace = adapter.os.replace
    monkeypatch.setattr(adapter.os, "fsync", lambda fd: trace.append("sync"))

    def replace_record(source, target):
        trace.append("replace")
        original_replace(source, target)

    monkeypatch.setattr(adapter.os, "replace", replace_record)
    adapter.atomic(tmp_path / "record.json", {"value": 1})
    assert trace == ["sync", "replace", "sync"]


def test_runner_process_journal_wait_and_log_sync_order(tmp_path, monkeypatch):
    trace = []
    store = adapter.FileInvocationStore(tmp_path, tmp_path)
    store.run = tmp_path
    lock, registry_lock = Mock(), Mock()
    lock.fileno.return_value, registry_lock.fileno.return_value = 71, 72
    process = Mock(pid=123)
    process.wait.side_effect = lambda: trace.append("wait") or 7

    def launch(argv, **kwargs):
        assert kwargs["pass_fds"] == (71, 72)
        assert kwargs["cwd"] == tmp_path
        assert kwargs["stdin"] is adapter.subprocess.DEVNULL
        assert kwargs["shell"] is False
        assert kwargs["umask"] == 0o077
        assert argv[-1] == "prompt"
        trace.append("launch")
        return process

    monkeypatch.setattr(adapter.subprocess, "Popen", launch)
    monkeypatch.setattr(adapter, "process_identity", lambda pid: "identity")
    monkeypatch.setattr(
        adapter, "atomic", lambda path, record: trace.append((path.name, record))
    )
    monkeypatch.setattr(adapter.os, "fsync", lambda fd: trace.append("sync"))
    binding = AssignmentBinding(
        "TASK",
        "test/repo",
        "a" * 40,
        "codex/task",
        str(tmp_path),
        "model",
        "medium",
        "false",
        "auto_review",
        "start",
        "digest",
    )
    assert (
        adapter.CodexProcessRunner(store, lock, registry_lock).run(
            VerifiedAssignment(binding), "prompt"
        )
        == 7
    )
    assert trace == [
        "launch",
        ("process.json", {"pid": 123, "starttime": "identity"}),
        "wait",
        "sync",
        "sync",
    ]


def test_failed_launch_keeps_logs_without_process_or_outcome(tmp_path, monkeypatch):
    store = adapter.FileInvocationStore(tmp_path, tmp_path)
    store.run = tmp_path
    monkeypatch.setattr(
        adapter.subprocess, "Popen", Mock(side_effect=OSError("no executable"))
    )
    binding = AssignmentBinding(
        "TASK",
        "test/repo",
        "a" * 40,
        "codex/task",
        str(tmp_path),
        "model",
        "medium",
        "false",
        "auto_review",
        "start",
        "digest",
    )
    with pytest.raises(OSError):
        adapter.CodexProcessRunner(store, Mock(), Mock()).run(
            VerifiedAssignment(binding), "prompt"
        )
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "events.jsonl",
        "stderr.log",
    ]


@pytest.mark.parametrize(
    "failure", [None, OSError, RuntimeError, ReadRefusal, KeyboardInterrupt]
)
@pytest.mark.parametrize("exit_code", [0, 7])
def test_optional_handoff_after_release_preserves_execution(
    lifecycle, failure, exit_code
):
    trace, preflight, scope, store, runner, request, verified = lifecycle
    result = ExecutionResult(
        "TASK", "STOPPED_RECONCILE", "unchanged", "/logs", exit_code
    )
    runner.run.side_effect = lambda *_: trace.append("run") or exit_code
    store.result.side_effect = lambda *_: trace.append("result") or result

    def observe(assignment, actual):
        assert trace[-2:] == ["release", "result"]
        assert ("finish", exit_code) in trace
        assert assignment == verified and actual is result
        trace.append("handoff")
        if failure:
            raise failure("synthetic private failure")

    handoff = Mock()
    handoff.execute.side_effect = observe
    assert StartUseCase(preflight, scope, handoff).execute(request) is result
    assert trace[-1] == "handoff"


def test_automation_environment_removed_from_child_only(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_AUTOMATION_APP_ID", "synthetic")
    monkeypatch.setenv("GITHUB_AUTOMATION_OTHER", "synthetic")
    monkeypatch.setenv("NOTION_AUTOMATION_TOKEN", "synthetic")
    monkeypatch.setenv("NOTION_CODER_TOKEN", "synthetic-coder")
    monkeypatch.setenv("UNRELATED_ENV", "retained")
    store = adapter.FileInvocationStore(tmp_path, tmp_path)
    store.run = tmp_path
    binding = AssignmentBinding(
        "TASK",
        "test/repo",
        "a" * 40,
        "codex/task",
        str(tmp_path),
        "model",
        "medium",
        "false",
        "auto_review",
        "start",
        "digest",
    )

    def launch(argv, **kwargs):
        env = kwargs["env"]
        assert not any(
            key.startswith(("GITHUB_AUTOMATION_", "NOTION_AUTOMATION_")) for key in env
        )
        assert env["NOTION_CODER_TOKEN"] == "synthetic-coder"
        assert env["UNRELATED_ENV"] == "retained"
        assert 'approvals_reviewer="auto_review"' in argv
        return Mock(pid=123, wait=lambda: 0)

    monkeypatch.setattr(adapter.subprocess, "Popen", launch)
    monkeypatch.setattr(adapter, "process_identity", lambda _: "synthetic")
    assert (
        adapter.CodexProcessRunner(store, Mock(), Mock()).run(
            VerifiedAssignment(binding), "prompt"
        )
        == 0
    )
    assert adapter.os.environ["GITHUB_AUTOMATION_APP_ID"] == "synthetic"


def test_version_probe_also_strips_automation_environment(monkeypatch):
    monkeypatch.setenv("GITHUB_AUTOMATION_APP_ID", "synthetic")
    monkeypatch.setenv("NOTION_AUTOMATION_TOKEN", "synthetic")

    def probe(argv, **kwargs):
        assert argv == ["codex", "--version"]
        assert not any(
            key.startswith(("GITHUB_AUTOMATION_", "NOTION_AUTOMATION_"))
            for key in kwargs["env"]
        )
        return Mock(returncode=0, stdout="codex-cli 0.174.0\n")

    monkeypatch.setattr(adapter.subprocess, "run", probe)
    assert adapter.CodexProcessRunner(Mock(), Mock(), Mock()).version() == (
        0,
        "codex-cli 0.174.0",
    )


def test_opt_in_validation_refuses_before_scope_or_process(lifecycle):
    trace, preflight, scope, store, runner, request, _ = lifecycle

    class RefusingHook:
        def prepare_dispatch(self, assignment):
            raise ReadRefusal("Automation authorization assignment mismatch")

    with pytest.raises(ReadRefusal, match="assignment mismatch"):
        StartUseCase(preflight, scope, RefusingHook()).execute(request)
    assert trace == ["preflight"]

    store.create.assert_not_called()
    runner.run.assert_not_called()


def test_opt_in_effective_prompt_is_recorded_and_sent(lifecycle, tmp_path):
    import json

    from commander.application.dispatch.execution import ReceiptContextPins

    _, preflight, scope, store, runner, request, verified = lifecycle
    actual = adapter.FileInvocationStore(tmp_path, tmp_path)
    actual.run = tmp_path / "run-000001"
    actual.run.mkdir()
    pins = ReceiptContextPins("page", "revision")
    store.receipt_prompt.side_effect = actual.receipt_prompt

    class Hook:
        def prepare_dispatch(self, assignment):
            assert assignment == verified
            return pins

        def execute(self, assignment, result):
            pass

    StartUseCase(preflight, scope, Hook()).execute(request)
    recorded = json.loads((actual.run / "effective-prompt.json").read_text())
    effective = runner.run.call_args.args[1]
    assert recorded["prompt"] == effective
    assert recorded["sha256"] == hashlib.sha256(effective.encode()).hexdigest()
    assert effective.startswith("prompt\n")
    assert "receipt-context" in effective
    assert verified.binding.prompt_sha256 == hashlib.sha256(b"prompt").hexdigest()
    store.create.assert_called_once_with(verified, "prompt", "codex-cli 0.174.0")
