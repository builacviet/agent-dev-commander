"""Offline integrated wiring, lifecycle and observation recovery regressions."""

import fcntl
import hashlib
import json
from dataclasses import asdict, replace
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest
from commander.application.ci_handoff.effects import (
    HandoffEvent,
    ReconciliationRequired,
)
from commander.application.ci_handoff.evidence import EvidenceUnavailable, Outcome
from commander.application.ci_handoff.post_exit import (
    HandoffPins,
    ObservationPhase,
    PostExitCandidate,
    PostExitHandoff,
)
from commander.application.dispatch.execution import (
    ExecutionResult,
    ResumeUseCase,
    StartUseCase,
)
from commander.application.dispatch.preflight import (
    AssignmentBinding,
    ResumeAssignment,
    StartAssignment,
    VerifiedAssignment,
)
from commander.composition.ci_handoff_deps import (
    OfflineHandoffInputs,
    post_exit_dependencies,
)
from commander.composition.dispatch_deps import execution_dependencies
from commander.infrastructure.ci_handoff.identity import (
    GitHubIdentity,
    NotionIdentity,
    PermissionProfile,
)
from commander.infrastructure.ci_handoff.journal import FileObservationStore
from commander.infrastructure.ci_handoff.transport import HttpReply
from commander.infrastructure.dispatch import execution as dispatch
from test_ci_handoff_effects import Rig
from test_ci_handoff_reader import (
    BASE,
    BLOB,
    HEADING,
    PAGE,
    REPO,
    WORKFLOW_ID,
)
from test_ci_handoff_reader import marker_setup as marker_setup  # noqa: PLC0414 -- pytest fixture export
from test_ci_handoff_reader import setup as setup  # noqa: PLC0414 -- pytest fixture export

BOT = "00000000-0000-0000-0000-000000000002"


@pytest.fixture
def integrated(setup):
    s = setup
    session = "11111111-1111-1111-1111-111111111111"
    s.binding = replace(s.binding, session=session)
    s.request = replace(s.request, binding=s.binding)
    s.verified.evidence = (
        replace(s.verified.evidence[0], binding=s.binding, latest_authorized=s.binding),
        *(replace(item, binding=s.binding) for item in s.verified.evidence[1:]),
    )
    events = s.run_dir / "events.jsonl"
    events.write_text(events.read_text().replace("session-1", session))
    s.tmp_path.chmod(0o700)
    s.run_dir.parent.chmod(0o700)
    s.run_dir.chmod(0o700)
    assignment = VerifiedAssignment(
        AssignmentBinding(
            s.binding.task,
            REPO,
            BASE,
            s.binding.branch,
            "/synthetic/worktree",
            "model",
            "medium",
            "false",
            "auto_review",
            "start",
            hashlib.sha256(b"prompt").hexdigest(),
        )
    )
    metadata = json.loads((s.run_dir / "invocation.json").read_text())
    metadata.update(asdict(assignment.binding))
    (s.run_dir / "invocation.json").write_text(json.dumps(metadata))
    for path in s.run_dir.iterdir():
        path.chmod(0o600)
    pins = HandoffPins(
        PAGE, s.task_reader.digest, HEADING, "status-id", WORKFLOW_ID, BLOB, 105, BOT
    )
    result = ExecutionResult(
        s.binding.task, "STOPPED_RECONCILE", "committed", str(s.run_dir), 0
    )
    candidate = PostExitCandidate(assignment, s.request, pins)
    candidates = Mock()
    candidates.verify.return_value = candidate
    writes = []
    comments = {"github": [], "notion": []}
    s.pr.update(node_id="PR_synthetic", draft=True)
    s.properties["Status"].update(id="status-id", type="status")
    page = s.page

    def exchange(url, *, headers, data, timeout, max_bytes, method=None):
        assert headers["Authorization"] == "Bearer synthetic-offline"
        method = method or ("GET" if data is None else "POST")
        path = urlsplit(url).path
        if method == "GET":
            if path.endswith("/issues/34/comments"):
                value = comments["github"]
            elif path == "/v1/comments":
                value = {
                    "results": comments["notion"],
                    "has_more": False,
                    "next_cursor": None,
                }
            else:
                client = (
                    s.github if url.startswith("https://api.github.com") else s.notion
                )
                resource = url.removeprefix("https://api.github.com").removeprefix(
                    "https://api.notion.com"
                )
                reply = client.read(resource, timeout=timeout, max_bytes=max_bytes)
                return HttpReply(reply.status, reply.body)
            return HttpReply(200, json.dumps(value).encode())
        payload = json.loads(data)
        writes.append(path)
        if path == "/graphql":
            s.pr["draft"] = False
            value = {
                "data": {
                    "markPullRequestReadyForReview": {
                        "pullRequest": {"id": "PR_synthetic", "isDraft": False}
                    }
                }
            }
        elif path.endswith("/issues/34/comments"):
            value = {
                "id": 1,
                "body": payload["body"],
                "user": {"id": 105, "type": "Bot"},
                "issue_url": f"https://api.github.com/repos/{REPO}/issues/34",
                "html_url": f"https://github.com/{REPO}/pull/34#issuecomment-1",
            }
            comments["github"].append(value)
        elif method == "PATCH":
            s.properties["Status"]["status"]["name"] = payload["properties"][
                "status-id"
            ]["status"]["name"]
            value = page
        else:
            assert path == "/v1/comments"
            body = payload["rich_text"][0]["text"]["content"]
            value = {
                "id": "00000000-0000-0000-0000-000000000003",
                "created_by": {"id": BOT},
                "parent": {"page_id": PAGE},
                "rich_text": [
                    {"type": "text", "plain_text": body, "text": {"content": body}}
                ],
            }
            comments["notion"].append(value)
        return HttpReply(
            201 if path.endswith("/issues/34/comments") else 200,
            json.dumps(value).encode(),
        )

    inputs = OfflineHandoffInputs(
        s.tmp_path,
        pins,
        GitHubIdentity(
            REPO, "synthetic-offline", 200, lambda: 100, 105, PermissionProfile.EFFECT
        ),
        NotionIdentity(BOT, "synthetic-offline", PAGE),
        exchange,
        candidates,
        s.verified,
        s.events,
    )
    operation = post_exit_dependencies(
        inputs, monotonic=s.clock.now, sleep=s.clock.sleep
    )
    return SimpleNamespace(**locals())


def observe(rig):
    return rig.operation.execute(rig.assignment, rig.result)


def test_composed_pass_fresh_completion_and_restart(integrated):
    r = integrated
    outcome = observe(r)
    assert outcome.observation.phase is ObservationPhase.COMPLETE
    assert outcome.observation.handoff.event is HandoffEvent.READY_FOR_TL_REVIEW
    assert len(r.writes) == 4
    assert r.operation.poll.settings.interval == 30
    assert r.operation.poll.settings.overall_timeout == 1800
    assert r.operation.poll.settings.request_timeout == 15
    assert r.operation.poll.settings.transient_limit == 3
    # A restarted operation observes again and reconciles the effect journal.
    r.operation = post_exit_dependencies(
        r.inputs, monotonic=r.s.clock.now, sleep=r.s.clock.sleep
    )
    assert observe(r).observation.handoff.event is HandoffEvent.READY_FOR_TL_REVIEW
    assert len(r.writes) == 4
    record = r.s.run_dir / "ci-handoff-observation.json"
    assert record.stat().st_mode & 0o777 == 0o600
    assert record.stat().st_size < 16 * 1024
    assert "synthetic-offline" not in record.read_text()
    assert (r.s.run_dir / "ci-handoff.json").exists()


def test_composed_fail_preserves_draft(integrated):
    r = integrated
    r.s.run["conclusion"] = "failure"
    r.s.jobs[0]["conclusion"] = "failure"
    outcome = observe(r)
    assert outcome.observation.handoff.event is HandoffEvent.CI_FAILED
    assert r.s.pr["draft"] is True
    assert len(r.writes) == 3


@pytest.mark.parametrize("missing", ["candidates", "verified", "events"])
def test_missing_trusted_source_never_initializes_providers(integrated, missing):
    r = integrated
    inputs = replace(
        r.inputs, **{missing: None}, exchange=Mock(side_effect=AssertionError)
    )
    assert post_exit_dependencies(inputs) is None
    assert r.s.github.calls == r.s.notion.calls == []
    assert not list(r.s.run_dir.glob("ci-handoff*"))


def test_default_composition_disabled_without_environment_or_auth(monkeypatch):
    monkeypatch.setenv("GITHUB_AUTOMATION_TOKEN", "synthetic-ignored")
    monkeypatch.setenv("NOTION_AUTOMATION_TOKEN", "synthetic-ignored")
    assert post_exit_dependencies() is None
    start, resume = execution_dependencies()
    assert start.post_exit is resume.post_exit is None


@pytest.mark.parametrize(
    "change", ["none", "malformed", "assignment", "pins", "base", "session"]
)
def test_unverified_opt_in_no_provider_or_observation(integrated, change):
    r = integrated
    candidate = r.candidate
    if change == "none":
        candidate = None
    elif change == "malformed":
        candidate = {}
    elif change == "assignment":
        candidate = replace(
            candidate, assignment=replace(r.assignment, prior_invocation="wrong")
        )
    elif change == "pins":
        candidate = replace(candidate, pins=replace(r.pins, revision="f" * 64))
    elif change == "base":
        candidate = replace(candidate, request=replace(r.s.request, base="f" * 40))
    else:
        r.assignment = replace(r.assignment, session="different-session")
        candidate = replace(candidate, assignment=r.assignment)
    r.candidates.verify.return_value = candidate
    assert observe(r).observation is None
    assert r.s.github.calls == r.s.notion.calls == []
    assert not list(r.s.run_dir.glob("ci-handoff*"))


@pytest.mark.parametrize(
    "proof", ["local", "event", "head", "base", "dirty", "superseded", "failed"]
)
def test_ineligible_or_stale_evidence_never_mutates(integrated, proof):
    r = integrated
    if proof == "local":
        r.s.verified.evidence = None
    elif proof == "event":
        r.s.events.proof = None
    elif proof == "head":
        r.s.pr["head"]["sha"] = "f" * 40
    elif proof == "base":
        r.s.github.routes[f"/repos/{REPO}/git/ref/heads/main"]["object"]["sha"] = (
            "f" * 40
        )
    elif proof == "superseded":
        (r.s.run_dir.parent / "run-000002").mkdir(mode=0o700)
    else:
        outcome = r.s.run_dir / "outcome.json"
        record = json.loads(outcome.read_text())
        if proof == "dirty":
            record["worktree_after"]["dirty"] = True
        else:
            record["exit_code"] = 1
        outcome.write_text(json.dumps(record))
    result = observe(r)
    assert not r.writes
    assert (
        result.observation is None
        or result.observation.phase is ObservationPhase.INCOMPLETE
    )
    assert not (r.s.run_dir / "ci-handoff.json").exists()


@pytest.mark.parametrize(
    "mode", ["timeout", "interrupt", "pending-pass", "unavailable"]
)
def test_polling_no_locks_and_bounded_observation(integrated, mode):
    r = integrated
    r.s.run.update(status="in_progress", conclusion=None)
    sleeps = []

    def sleep(seconds):
        # Both names must be acquirable during every sleep.
        for path in (r.s.tmp_path / "registry.lock", r.s.run_dir.parent / "lock"):
            with path.open("r+b") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        sleeps.append(seconds)
        if mode == "interrupt":
            raise KeyboardInterrupt
        if mode == "pending-pass":
            r.s.run.update(status="completed", conclusion="success")
        r.s.clock.sleep(seconds)

    r.operation.poll.sleep = sleep
    if mode == "unavailable":
        r.operation.poll.reader.read = Mock(
            side_effect=EvidenceUnavailable("private-error")
        )
    result = observe(r)
    expected = {
        "timeout": Outcome.TIMEOUT,
        "interrupt": Outcome.INTERRUPTED,
        "pending-pass": Outcome.PASS,
        "unavailable": Outcome.UNAVAILABLE,
    }[mode]
    assert result.observation.decision.outcome is expected
    assert all(value <= 30 for value in sleeps)
    if mode != "pending-pass":
        assert not r.writes
        assert result.observation.handoff is None


@pytest.mark.parametrize(
    "damage",
    ["malformed", "symlink", "binding", "oversized", "private", "temp", "concurrent"],
)
def test_observation_refusals_precede_effects(integrated, damage):
    r = integrated
    store = r.operation.observations
    path = r.s.run_dir / "ci-handoff-observation.json"
    if damage in ("binding", "concurrent"):
        store.load(r.candidate)
        from commander.application.ci_handoff.evidence import Decision
        from commander.application.ci_handoff.post_exit import Observation

        store.save(
            r.candidate,
            Observation(
                ObservationPhase.POLLING, Decision(Outcome.PENDING, "Awaiting evidence")
            ),
        )
        value = json.loads(path.read_text())
        if damage == "binding":
            value["binding"]["request"]["head"] = "f" * 40
        else:
            value["timestamp"] = "2026-01-01T00:00:00+00:00"
        path.write_text(json.dumps(value))
        if damage == "concurrent":
            with pytest.raises(ReconciliationRequired):
                store.save(
                    r.candidate,
                    Observation(
                        ObservationPhase.POLLING,
                        Decision(Outcome.PENDING, "Awaiting evidence"),
                    ),
                )
            return
    elif damage == "symlink":
        path.symlink_to(r.s.run_dir / "outcome.json")
    elif damage == "temp":
        path.with_suffix(".tmp").write_text("exclusive interrupted persistence")
    else:
        path.write_text("x" * (17000 if damage == "oversized" else 1))
        path.chmod(0o644 if damage == "private" else 0o600)
    observe(r)
    assert not r.writes
    assert r.s.github.calls == r.s.notion.calls == []


def test_fresh_completion_rejects_changed_evidence_after_poll(integrated):
    r = integrated
    original = r.operation.poll.execute

    def poll(request):
        decision = original(request)
        r.s.pr["head"]["sha"] = "f" * 40
        return decision

    r.operation.poll.execute = poll
    result = observe(r)
    assert result.observation.decision.outcome is Outcome.RECONCILE
    assert result.observation.handoff.event is None
    assert not r.writes


@pytest.mark.parametrize("applied", [True, False])
def test_partial_effect_journal_recovery_never_replays_uncertain_write(
    tmp_path, applied
):
    r = Rig(tmp_path)
    assignment = VerifiedAssignment(
        AssignmentBinding(
            r.request.binding.task,
            REPO,
            r.request.base,
            r.request.binding.branch,
            "/synthetic",
            "model",
            "medium",
            "false",
            "auto_review",
            "start",
            "a" * 64,
        )
    )
    pins = HandoffPins(
        r.usecase.notion.client.page,
        r.usecase.notion.reader.digest,
        r.usecase.notion.reader.heading,
        "status-id",
        1,
        "a" * 40,
        105,
        BOT,
    )
    candidate = PostExitCandidate(assignment, r.request, pins)
    # Bind real existing registry/outcome format to this explicitly synthetic case.
    dispatch.atomic(
        r.run / "invocation.json",
        {
            **dispatch.authority_record(assignment),
            "invocation": r.run.name,
        },
    )
    dispatch.atomic(
        r.run / "outcome.json",
        {"exit_code": 0, "worktree_after": {"head": r.request.head, "dirty": False}},
    )
    (r.run / "events.jsonl").write_text(
        '{"type":"thread.started","thread_id":"session-1"}\n{"type":"turn.started"}\n{"type":"turn.completed"}\n'
    )
    (r.run / "events.jsonl").chmod(0o600)
    from commander.application.ci_handoff.polling import PollHandoff

    source = Mock()
    source.verify.return_value = candidate
    operation = PostExitHandoff(
        source,
        pins,
        PollHandoff(r.evidence, lambda: 0, lambda _: None),
        r.usecase,
        FileObservationStore(r.root),
    )
    result = ExecutionResult(
        assignment.binding.task, "STOPPED_RECONCILE", "committed", str(r.run), 0
    )
    if applied:
        r.provider.fail_after = "github_comment"
    else:
        r.provider.fail_before = "github_comment"
    assert operation.execute(assignment, result).observation.handoff.event is None
    before = len(r.provider.writes)
    operation.observations = FileObservationStore(r.root)
    recovered = operation.execute(assignment, result)
    if applied:
        assert recovered.observation.handoff.event is HandoffEvent.READY_FOR_TL_REVIEW
        assert r.provider.writes.count("github_comment") == 1
    else:
        assert recovered.observation.handoff.event is None
        assert len(r.provider.writes) == before


@pytest.mark.parametrize("failed", [False, True])
@pytest.mark.parametrize("concrete_source", [False, True])
@pytest.mark.parametrize("resume", [False, True])
def test_real_execution_scope_composed_post_exit_after_both_locks(
    integrated, marker_setup, monkeypatch, resume, concrete_source, failed
):
    r = integrated
    if resume:
        assignment = replace(
            r.assignment,
            binding=replace(r.assignment.binding, operation="resume"),
            session=r.s.binding.session,
            prior_invocation="run-000001",
        )
        binding = replace(r.s.binding, invocation="run-000002")
        request = replace(r.s.request, binding=binding)
        r.s.verified.evidence = tuple(
            replace(item, binding=binding) for item in r.s.verified.evidence
        )
        r.s.verified.evidence = (
            replace(r.s.verified.evidence[0], latest_authorized=binding),
            *r.s.verified.evidence[1:],
        )
        candidate = replace(r.candidate, assignment=assignment, request=request)
    else:
        for path in r.s.run_dir.iterdir():
            path.unlink()
        r.s.run_dir.rmdir()
        assignment, candidate = r.assignment, r.candidate
    r.candidates.verify.return_value = candidate
    if concrete_source:
        from test_ci_handoff_source import configure

        r.assignment = assignment
        r.s.binding, r.s.request = candidate.request.binding, candidate.request
        configure(r)
        assert "merged" not in r.list_pr
        assert r.list_pr is not r.s.pr
        if resume:
            # Real correction rounds retain their earlier authenticated receipts.
            previous = {**r.receipt, "invocation": "run-000001", "head": "e" * 40}
            r.comments["github"].insert(
                0,
                {
                    **r.comment,
                    "id": 49,
                    "body": "```commander-handoff-receipt-v1\n"
                    + json.dumps(previous)
                    + "\n```",
                },
            )
    if failed:
        r.s.run["conclusion"] = r.s.jobs[0]["conclusion"] = "failure"
    monkeypatch.setattr(dispatch, "state_root", lambda _: r.s.tmp_path)
    monkeypatch.setattr(
        dispatch,
        "worktree_evidence",
        lambda _: {"head": r.s.request.head, "dirty": False},
    )
    monkeypatch.setattr(
        dispatch.CodexProcessRunner, "version", lambda _: (0, "codex-cli 0.174.0")
    )
    monkeypatch.setattr(dispatch.CodexProcessRunner, "prompt", lambda *_: "prompt")

    def child(runner, assigned, prompt):
        path = runner.store.run / "events.jsonl"
        path.write_text(
            json.dumps(
                {
                    "type": "thread.started",
                    "thread_id": candidate.request.binding.session,
                }
            )
            + '\n{"type":"turn.started"}\n{"type":"turn.completed"}\n'
        )
        path.chmod(0o600)
        return 0

    monkeypatch.setattr(dispatch.CodexProcessRunner, "run", child)
    original_poll = r.operation.poll.execute

    def poll(request):
        directory = r.s.tmp_path / request.binding.task / request.binding.invocation
        assert json.loads((directory / "outcome.json").read_text())["exit_code"] == 0
        for path in (r.s.tmp_path / "registry.lock", directory.parent / "lock"):
            with path.open("r+b") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return original_poll(request)

    r.operation.poll.execute = poll
    preflight = Mock()
    preflight.execute.return_value = assignment
    values = {
        "task": assignment.binding.task,
        "repository": REPO,
        "base": BASE,
        "branch": assignment.binding.branch,
        "worktree": assignment.binding.worktree,
        "model": "model",
        "effort": "medium",
        "network": "false",
        "prompt": "/synthetic",
        "authorization": "/synthetic",
    }
    if resume:
        request = ResumeAssignment(**values, session=assignment.session)
        result = ResumeUseCase(
            preflight, dispatch.FileExecutionScope(), r.operation
        ).execute(request)
    else:
        result = StartUseCase(
            preflight, dispatch.FileExecutionScope(), r.operation
        ).execute(StartAssignment(**values))
    assert result.exit_code == 0
    assert len(r.writes) == (3 if failed else 4)
    directory = (
        r.s.tmp_path
        / candidate.request.binding.task
        / candidate.request.binding.invocation
    )
    observation = FileObservationStore(r.s.tmp_path).load(candidate)
    assert observation.handoff.event is (
        HandoffEvent.CI_FAILED if failed else HandoffEvent.READY_FOR_TL_REVIEW
    )
    assert directory.name == candidate.request.binding.invocation


def test_dispatch_factory_injects_same_optional_operation(integrated):
    start, resume = execution_dependencies(post_exit=integrated.operation)
    assert start.post_exit is resume.post_exit is integrated.operation


@pytest.mark.parametrize(
    "change",
    [
        {"exit_code": 1},
        {"exit_code": True},
        {"state": "AMBIGUOUS"},
        {"task": "OTHER"},
    ],
)
def test_ineligible_execution_never_requests_opt_in(integrated, change):
    r = integrated
    r.result = replace(r.result, **change)
    assert observe(r).observation is None
    r.candidates.verify.assert_not_called()
    assert not list(r.s.run_dir.glob("ci-handoff*"))


@pytest.mark.parametrize(
    "change",
    [
        {"github_actor": True},
        {"workflow_id": 0},
        {"revision": "invalid"},
        {"page": "../other"},
        {"notion_actor": "owner"},
    ],
)
def test_invalid_pins_rejected_without_provider_calls(integrated, change):
    r = integrated
    with pytest.raises(EvidenceUnavailable):
        post_exit_dependencies(replace(r.inputs, pins=replace(r.pins, **change)))
    assert not r.s.github.calls and not r.s.notion.calls and not r.writes


def test_observation_failure_after_terminal_poll_blocks_new_effects(integrated):
    r = integrated
    save = r.operation.observations.save
    calls = 0

    def fail_before_effects(candidate, observation):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise ReconciliationRequired("synthetic persistence failure")
        save(candidate, observation)

    r.operation.observations.save = fail_before_effects
    result = observe(r)
    assert "reconciliation" in result.reason
    assert not r.writes
    durable = FileObservationStore(r.s.tmp_path).load(r.candidate)
    assert durable.phase is ObservationPhase.POLLING


def test_new_invocation_after_poll_does_not_overwrite_old_observation(integrated):
    r = integrated
    poll = r.operation.poll.execute

    def supersede(request):
        decision = poll(request)
        (r.s.run_dir.parent / "run-000002").mkdir(mode=0o700)
        return decision

    r.operation.poll.execute = supersede
    result = observe(r)
    assert "reconciliation" in result.reason
    assert not r.writes
    record = json.loads((r.s.run_dir / "ci-handoff-observation.json").read_text())
    assert record["observation"]["phase"] == "polling"


@pytest.mark.parametrize("verdict", ["pass", "fail"])
@pytest.mark.parametrize("path_kind", ["sibling", "alias", "relative", "traversal"])
def test_completed_result_must_match_candidate_invocation(
    integrated, verdict, path_kind
):
    r = integrated
    if verdict == "fail":
        r.s.run["conclusion"] = "failure"
        r.s.jobs[0]["conclusion"] = "failure"
    if path_kind == "sibling":
        reference = str(r.s.run_dir.with_name("run-000000"))
    elif path_kind == "alias":
        alias = r.s.run_dir.with_name("alias")
        alias.symlink_to(r.s.run_dir, target_is_directory=True)
        reference = str(alias)
    elif path_kind == "relative":
        reference = r.s.run_dir.name
    else:
        reference = str(r.s.run_dir / ".." / r.s.run_dir.name)
    r.result = replace(r.result, log_directory=reference)
    result = observe(r)
    assert result.observation is None
    assert not r.writes
    assert not r.s.github.calls and not r.s.notion.calls
    assert not list(r.s.run_dir.glob("ci-handoff*"))


@pytest.mark.parametrize("verdict", ["pass", "fail"])
@pytest.mark.parametrize("error", [ReconciliationRequired, OSError, KeyboardInterrupt])
def test_final_observation_refusal_never_claims_unsaved_completion(
    integrated, verdict, error
):
    r = integrated
    if verdict == "fail":
        r.s.run["conclusion"] = "failure"
        r.s.jobs[0]["conclusion"] = "failure"
    save = r.operation.observations.save
    calls = 0

    def refuse_final(candidate, observation):
        nonlocal calls
        calls += 1
        if calls == 3:
            raise error("synthetic final persistence refusal")
        save(candidate, observation)

    r.operation.observations.save = refuse_final
    result = observe(r)
    durable = FileObservationStore(r.s.tmp_path).load(r.candidate)
    assert durable.phase is ObservationPhase.EFFECTS
    assert result.observation == durable
    assert result.observation.handoff is None
    assert (
        "Interrupted" if error is KeyboardInterrupt else "reconciliation"
    ) in result.reason
    journal = (r.s.run_dir / "ci-handoff.json").read_bytes()
    writes = list(r.writes)
    # Explicit recovery rechecks exact evidence and adopts completed journal steps.
    r.operation = post_exit_dependencies(
        r.inputs, monotonic=r.s.clock.now, sleep=r.s.clock.sleep
    )
    recovered = observe(r)
    assert recovered.observation.phase is ObservationPhase.COMPLETE
    assert recovered.observation.handoff.event is (
        HandoffEvent.READY_FOR_TL_REVIEW
        if verdict == "pass"
        else HandoffEvent.CI_FAILED
    )
    assert r.writes == writes
    assert (r.s.run_dir / "ci-handoff.json").read_bytes() == journal


@pytest.mark.parametrize("failed", [False, True])
def test_real_marker_parser_in_offline_composition(integrated, marker_setup, failed):
    from commander.infrastructure.ci_handoff.github import JobLogEventSource

    r, s = integrated, marker_setup
    r.inputs = replace(r.inputs, events=JobLogEventSource())
    r.operation = post_exit_dependencies(
        r.inputs, monotonic=s.clock.now, sleep=s.clock.sleep
    )
    if failed:
        s.run["conclusion"] = s.jobs[0]["conclusion"] = "failure"
    result = observe(r)
    assert result.observation.decision.outcome is (
        Outcome.FAIL if failed else Outcome.PASS
    )
    assert result.observation.handoff.event is (
        HandoffEvent.CI_FAILED if failed else HandoffEvent.READY_FOR_TL_REVIEW
    )
    assert r.writes  # Only the existing fully fake exchange; no provider access.
