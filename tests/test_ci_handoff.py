"""Offline CI evidence and polling regressions; no provider or registry access."""

from dataclasses import replace

import pytest

from commander.application.ci_handoff.evidence import (
    Binding,
    Declaration,
    EvidenceUnavailable,
    HandoffRequest,
    InvalidInput,
    Invocation,
    Job,
    LocalHandoff,
    Outcome,
    Publication,
    PullRequest,
    Run,
    Snapshot,
    State,
    TransientReadError,
)
from commander.application.ci_handoff.policy import decide
from commander.application.ci_handoff.polling import PollHandoff, PollSettings

HEAD, BASE, MERGE, OTHER = (letter * 40 for letter in "abcd")
REPO = "builacviet/agent-dev-commander"


@pytest.fixture
def candidate():
    binding = Binding("PERF-05A", REPO, "codex/perf-05a", "session-1", "invocation-1")
    request = HandoffRequest(binding, 34, HEAD, BASE)
    jobs = tuple(
        Job(100, 1, key, name, State.SUCCESS, MERGE, "refs/pull/34/merge")
        for key, name in (
            ("checks", "Commander checks"),
            ("image-smoke", "Commander image smoke"),
        )
    )
    run = Run(
        100,
        10,
        1,
        REPO,
        34,
        HEAD,
        BASE,
        ".github/workflows/ci.yml",
        "pull_request",
        "opened",
        True,
        State.SUCCESS,
        MERGE,
        (BASE, HEAD),
        jobs,
    )
    snapshot = Snapshot(
        Invocation(binding, binding, True, State.SUCCESS, 0),
        LocalHandoff(
            binding, HEAD, True, True, Declaration.COMPLETE, Declaration.COMPLETE
        ),
        Publication(binding, 34, HEAD, True),
        PullRequest(REPO, 34, binding.branch, HEAD, "main", BASE, True),
        True,
        (run,),
    )
    return request, snapshot


def changed_run(snapshot, **changes):
    return replace(snapshot, runs=(replace(snapshot.runs[0], **changes),))


def changed_job(snapshot, index=0, **changes):
    jobs = list(snapshot.runs[0].jobs)
    jobs[index] = replace(jobs[index], **changes)
    return changed_run(snapshot, jobs=tuple(jobs))


@pytest.mark.parametrize("action", ["opened", "reopened", "synchronize"])
def test_exact_commander_pass(candidate, action):
    request, snapshot = candidate
    result = decide(request, changed_run(snapshot, action=action))
    assert (result.outcome, result.run_id, result.attempt, result.tested_merge) == (
        Outcome.PASS,
        100,
        1,
        MERGE,
    )


@pytest.mark.parametrize(
    "part,changes",
    [
        ("invocation", {"authorization_current": False}),
        ("invocation", {"terminal": State.PENDING}),
        ("invocation", {"terminal": State.FAILURE}),
        ("invocation", {"exit_code": 1}),
        ("invocation", {"exit_code": None}),
        ("local", {"clean": False}),
        ("local", {"complete": False}),
        ("local", {"head": OTHER}),
        ("local", {"checks": Declaration.INCOMPLETE}),
        ("local", {"self_review": Declaration.FAILED}),
        ("publication", {"pr": 35}),
        ("publication", {"head": OTHER}),
        ("publication", {"confirmed": False}),
        ("pr", {"repository": "builacviet/agent-workflow"}),
        ("pr", {"number": 35}),
        ("pr", {"branch": "codex/other"}),
        ("pr", {"head": OTHER}),
        ("pr", {"base": OTHER}),
        ("pr", {"target": "release"}),
        ("pr", {"open": False}),
    ],
)
def test_eligibility_never_inferred_from_exit_zero(candidate, part, changes):
    request, snapshot = candidate
    snapshot = replace(snapshot, **{part: replace(getattr(snapshot, part), **changes)})
    assert decide(request, snapshot).outcome is Outcome.RECONCILE


@pytest.mark.parametrize(
    "field", ["task", "repository", "branch", "session", "invocation"]
)
@pytest.mark.parametrize(
    "part", ["invocation", "latest_authorized", "local", "publication"]
)
def test_all_binding_fields_must_match(candidate, field, part):
    request, snapshot = candidate
    binding = replace(request.binding, **{field: "different"})
    if part == "latest_authorized":
        snapshot = replace(
            snapshot, invocation=replace(snapshot.invocation, latest_authorized=binding)
        )
    else:
        snapshot = replace(
            snapshot, **{part: replace(getattr(snapshot, part), binding=binding)}
        )
    assert decide(request, snapshot).outcome is Outcome.RECONCILE


@pytest.mark.parametrize(
    "changes",
    [
        {"repository": "builacviet/agent-workflow"},
        {"pr": 35},
        {"head": OTHER},
        {"base": OTHER},
        {"workflow": ".github/workflows/other.yml"},
        {"event": "push"},
        {"event": "pull_request_target"},
        {"action": "ready_for_review"},
        {"trusted_workflow": False},
        {"tested_merge": HEAD},
        {"tested_merge": BASE},
        {"tested_merge": "badge-green"},
        {"tested_merge": None},
        {"merge_parents": (HEAD, BASE)},
        {"merge_parents": (BASE, OTHER)},
        {"merge_parents": (BASE, HEAD, OTHER)},
        {"state": State.CANCELLED},
        {"state": State.AMBIGUOUS},
        {"id": 0},
        {"number": -1},
        {"attempt": 0},
    ],
)
def test_run_provenance_and_merge_are_required(candidate, changes):
    request, snapshot = candidate
    assert (
        decide(request, changed_run(snapshot, **changes)).outcome is Outcome.RECONCILE
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"checkout_sha": HEAD},
        {"checkout_sha": OTHER},
        {"checkout_sha": None},
        {"checkout_ref": "refs/heads/codex/perf-05a"},
        {"checkout_ref": "refs/pull/35/merge"},
        {"checkout_ref": None},
        {"name": "Commander optional checks"},
        {"key": "other"},
        {"run_id": 99},
        {"attempt": 2},
        {"state": State.CANCELLED},
        {"state": State.AMBIGUOUS},
    ],
)
@pytest.mark.parametrize("index", [0, 1])
def test_each_required_job_needs_own_provenance(candidate, changes, index):
    request, snapshot = candidate
    assert (
        decide(request, changed_job(snapshot, index, **changes)).outcome
        is Outcome.RECONCILE
    )


def test_missing_pending_cancelled_and_exact_failure_are_distinct(candidate):
    request, snapshot = candidate
    assert decide(request, replace(snapshot, runs=())).outcome is Outcome.PENDING
    assert (
        decide(request, replace(snapshot, runs_complete=False)).outcome
        is Outcome.RECONCILE
    )
    assert decide(request, changed_run(snapshot, jobs=())).outcome is Outcome.RECONCILE
    pending = changed_job(
        snapshot, state=State.PENDING, checkout_sha=None, checkout_ref=None
    )
    assert decide(request, pending).outcome is Outcome.RECONCILE
    pending = changed_run(pending, state=State.PENDING)
    assert decide(request, pending).outcome is Outcome.PENDING
    no_checkout = changed_run(pending, tested_merge=None, merge_parents=(), jobs=())
    assert decide(request, no_checkout).outcome is Outcome.PENDING
    failed = changed_job(snapshot, state=State.FAILURE)
    assert decide(request, failed).outcome is Outcome.RECONCILE
    failed = changed_run(failed, state=State.FAILURE)
    assert decide(request, failed).outcome is Outcome.FAIL
    assert (
        decide(request, changed_job(failed, checkout_sha=HEAD)).outcome
        is Outcome.RECONCILE
    )
    assert (
        decide(request, changed_run(snapshot, state=State.FAILURE)).outcome
        is Outcome.RECONCILE
    )


def test_latest_attempt_and_latest_run_override_historical_success(candidate):
    request, snapshot = candidate
    first = snapshot.runs[0]
    second = replace(
        first,
        attempt=2,
        state=State.PENDING,
        jobs=tuple(replace(job, attempt=2, state=State.PENDING) for job in first.jobs),
    )
    for runs in ((first, second), (second, first)):
        result = decide(request, replace(snapshot, runs=runs))
        assert (result.outcome, result.attempt) == (Outcome.PENDING, 2)
    cancelled = replace(first, id=101, number=11, state=State.CANCELLED)
    result = decide(request, replace(snapshot, runs=(cancelled, first)))
    assert (result.outcome, result.run_id) == (Outcome.RECONCILE, 101)
    # A latest successful run cannot reuse jobs from an older attempt.
    assert (
        decide(request, changed_run(snapshot, attempt=2)).outcome is Outcome.RECONCILE
    )


@pytest.mark.parametrize("changes", [{}, {"id": 101}, {"number": 11}, {"head": OTHER}])
def test_duplicate_or_conflicting_run_identity_requires_reconciliation(
    candidate, changes
):
    request, snapshot = candidate
    run = snapshot.runs[0]
    duplicate = replace(run, **changes)
    assert (
        decide(request, replace(snapshot, runs=(run, duplicate))).outcome
        is Outcome.RECONCILE
    )


def test_duplicate_job_identity_requires_reconciliation(candidate):
    request, snapshot = candidate
    jobs = snapshot.runs[0].jobs
    assert (
        decide(request, changed_run(snapshot, jobs=jobs + (jobs[0],))).outcome
        is Outcome.RECONCILE
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"pr": True},
        {"pr": 0},
        {"head": "green"},
        {"head": BASE},
        {"base": "B" * 40},
        {"binding": None},
    ],
)
def test_invalid_request_is_rejected_before_read(candidate, changes):
    request, _ = candidate
    clock, reader = Clock(), Reader([])
    with pytest.raises(InvalidInput):
        PollHandoff(reader, clock.now, clock.sleep).execute(replace(request, **changes))
    assert reader.calls == []


@pytest.mark.parametrize(
    "changes",
    [
        {"repository": "builacviet/agent-workflow"},
        {"task": ""},
        {"branch": "main"},
        {"session": ""},
        {"invocation": "bad\nvalue"},
    ],
)
def test_invalid_binding_and_other_repository_policy_rejected(candidate, changes):
    request, snapshot = candidate
    with pytest.raises(InvalidInput):
        decide(replace(request, binding=replace(request.binding, **changes)), snapshot)


def test_malformed_python_evidence_fails_closed(candidate):
    request, snapshot = candidate
    malformed = [
        None,
        {},
        replace(snapshot, runs=list(snapshot.runs)),
        replace(snapshot, invocation=replace(snapshot.invocation, exit_code=False)),
        replace(snapshot, local=replace(snapshot.local, clean=1)),
        changed_run(snapshot, state="SUCCESS"),
        changed_run(snapshot, attempt=True),
        changed_job(snapshot, state="SUCCESS"),
    ]
    for evidence in malformed:
        assert decide(request, evidence).outcome is Outcome.RECONCILE


class Clock:
    def __init__(self):
        self.value = 100.0
        self.sleeps = []

    def now(self):
        return self.value

    def sleep(self, seconds):
        assert seconds > 0
        self.sleeps.append(seconds)
        self.value += seconds


class Reader:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def read(self, request, *, timeout):
        self.calls.append((request, timeout))
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


def test_pending_to_pass_rechecks_all_evidence(candidate):
    request, snapshot = candidate
    reader = Reader([replace(snapshot, runs=()), snapshot])
    clock = Clock()
    result = PollHandoff(reader, clock.now, clock.sleep).execute(request)
    assert result.outcome is Outcome.PASS
    assert clock.sleeps == [30]
    assert reader.calls == [(request, 15), (request, 15)]


@pytest.mark.parametrize("change", ["head", "base", "invocation", "authorization"])
def test_changed_evidence_stops_polling(candidate, change):
    request, snapshot = candidate
    if change in ("head", "base"):
        changed = replace(snapshot, pr=replace(snapshot.pr, **{change: OTHER}))
    elif change == "invocation":
        changed = replace(
            snapshot,
            invocation=replace(
                snapshot.invocation,
                latest_authorized=replace(request.binding, invocation="new-invocation"),
            ),
        )
    else:
        changed = replace(
            snapshot,
            invocation=replace(snapshot.invocation, authorization_current=False),
        )
    reader = Reader([replace(snapshot, runs=()), changed, snapshot])
    clock = Clock()
    assert (
        PollHandoff(reader, clock.now, clock.sleep).execute(request).outcome
        is Outcome.RECONCILE
    )
    assert len(reader.calls) == 2
    assert len(reader.responses) == 1


def test_deadline_caps_sleep_and_read_without_failing_ci(candidate):
    request, snapshot = candidate
    pending = changed_run(snapshot, state=State.PENDING)
    reader = Reader([pending] * 3)
    clock = Clock()
    result = PollHandoff(
        reader, clock.now, clock.sleep, PollSettings(overall_timeout=65)
    ).execute(request)
    assert (result.outcome, result.run_id, result.tested_merge) == (
        Outcome.TIMEOUT,
        100,
        MERGE,
    )
    assert clock.sleeps == [30, 30, 5]
    assert [timeout for _, timeout in reader.calls] == [15, 15, 5]
    assert clock.value == 165


def test_default_overall_deadline_is_finite(candidate):
    request, snapshot = candidate
    reader = Reader([replace(snapshot, runs=())] * 60)
    clock = Clock()
    assert (
        PollHandoff(reader, clock.now, clock.sleep).execute(request).outcome
        is Outcome.TIMEOUT
    )
    assert len(reader.calls) == 60
    assert sum(clock.sleeps) == 1800


@pytest.mark.parametrize("elapsed", [65, 66])
def test_late_success_cannot_pass_after_deadline(candidate, elapsed):
    request, snapshot = candidate
    clock = Clock()

    class SlowReader:
        def read(self, request, *, timeout):
            assert timeout == 15
            clock.value += elapsed
            return snapshot

    result = PollHandoff(
        SlowReader(), clock.now, clock.sleep, PollSettings(overall_timeout=65)
    ).execute(request)
    assert result.outcome is Outcome.TIMEOUT
    assert clock.sleeps == []


def test_transient_errors_are_bounded_and_reset_after_successful_read(candidate):
    request, snapshot = candidate
    error = TransientReadError("private provider details")
    reader = Reader([error, error, error, snapshot])
    clock = Clock()
    result = PollHandoff(reader, clock.now, clock.sleep).execute(request)
    assert result.outcome is Outcome.UNAVAILABLE
    assert len(reader.calls) == 3
    assert clock.sleeps == [30, 30]
    assert "private" not in repr(result)
    reader = Reader([error, error, replace(snapshot, runs=()), error, error, snapshot])
    assert (
        PollHandoff(reader, clock.now, clock.sleep).execute(request).outcome
        is Outcome.PASS
    )
    assert len(reader.calls) == 6


@pytest.mark.parametrize(
    "error,outcome",
    [
        (EvidenceUnavailable("private"), Outcome.UNAVAILABLE),
        (KeyboardInterrupt(), Outcome.INTERRUPTED),
        (InterruptedError(), Outcome.INTERRUPTED),
    ],
)
def test_unavailable_and_interrupted_read_stop_without_retry(candidate, error, outcome):
    request, snapshot = candidate
    reader = Reader([error, snapshot])
    clock = Clock()
    result = PollHandoff(reader, clock.now, clock.sleep).execute(request)
    assert result.outcome is outcome
    assert "private" not in repr(result)
    assert len(reader.calls) == 1
    assert clock.sleeps == []


def test_sleep_interruption_preserves_pending_semantics(candidate):
    request, snapshot = candidate
    reader = Reader([replace(snapshot, runs=())])

    def interrupted(seconds):
        raise KeyboardInterrupt

    result = PollHandoff(reader, lambda: 100.0, interrupted).execute(request)
    assert result.outcome is Outcome.INTERRUPTED


@pytest.mark.parametrize(
    "changes",
    [
        {"interval": 0},
        {"interval": False},
        {"interval": float("nan")},
        {"overall_timeout": float("inf")},
        {"overall_timeout": 1801},
        {"request_timeout": 16},
        {"request_timeout": -1},
        {"transient_limit": 0},
        {"transient_limit": True},
        {"transient_limit": 4},
    ],
)
def test_invalid_poll_bounds_rejected(candidate, changes):
    reader, clock = Reader([]), Clock()
    with pytest.raises(InvalidInput):
        PollHandoff(reader, clock.now, clock.sleep, PollSettings(**changes))
    assert reader.calls == []


def test_nonadvancing_clock_cannot_loop_forever(candidate):
    request, snapshot = candidate
    reader = Reader([replace(snapshot, runs=())])
    result = PollHandoff(reader, lambda: 0.0, lambda seconds: None).execute(request)
    assert result.outcome is Outcome.UNAVAILABLE
    assert len(reader.calls) == 1


def test_backwards_clock_fails_closed(candidate):
    request, snapshot = candidate
    reader = Reader([snapshot])
    ticks = iter([10.0, 9.0])
    result = PollHandoff(reader, lambda: next(ticks), lambda seconds: None).execute(
        request
    )
    assert result.outcome is Outcome.UNAVAILABLE
    assert reader.calls == []


@pytest.mark.parametrize(
    "mutation",
    [
        "duplicate",
        "wrong-attempt",
        "cancelled",
        "checkout",
        "parents",
        "partial-proof",
        "untrusted",
        "wrong-head",
    ],
)
def test_absent_event_pending_still_rejects_known_conflicts(candidate, mutation):
    request, snapshot = candidate
    pending = changed_run(
        snapshot,
        state=State.PENDING,
        pr=0,
        base="",
        action="",
        tested_merge=None,
        merge_parents=(),
        jobs=(),
    )
    job = replace(
        snapshot.runs[0].jobs[0],
        state=State.PENDING,
        checkout_sha=None,
        checkout_ref=None,
    )
    if mutation == "duplicate":
        pending = changed_run(pending, jobs=(job, job))
    elif mutation == "wrong-attempt":
        pending = changed_run(pending, jobs=(replace(job, attempt=job.attempt + 1),))
    elif mutation == "cancelled":
        pending = changed_run(pending, jobs=(replace(job, state=State.CANCELLED),))
    elif mutation == "checkout":
        pending = changed_run(pending, jobs=(replace(job, checkout_sha=HEAD),))
    elif mutation == "parents":
        pending = changed_run(pending, merge_parents=(BASE, HEAD))
    elif mutation == "partial-proof":
        pending = changed_run(pending, pr=request.pr)
    elif mutation == "untrusted":
        pending = changed_run(pending, trusted_workflow=False)
    else:
        pending = changed_run(pending, head="d" * 40)
    assert decide(request, pending).outcome is Outcome.RECONCILE
