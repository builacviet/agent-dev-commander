"""Offline evidence tests for PERF-05; no live GitHub or Notion operations."""

from dataclasses import replace

import pytest

from scripts.ci_handoff import (
    CODER_BOT_ID,
    WORKFLOWS,
    Assignment,
    JobEvidence,
    Publication,
    Reconcile,
    RunEvidence,
    Verdict,
    candidate_from_dispatch,
    evaluate_ci,
)

BASE = "a" * 40
HEAD = "b" * 40
MERGE = "c" * 40
REPO = "builacviet/agent-workflow"


@pytest.fixture
def assignment():
    return Assignment(
        task="TASK-1",
        repository=REPO,
        base=BASE,
        branch="codex/task-1",
        invocation="run-000001",
        notion_page="1" * 32,
        allowed_paths=frozenset({"src/example.py", "tests/test_example.py"}),
    )


@pytest.fixture
def inspection(assignment):
    return {
        "state": "STOPPED_RECONCILE",
        "session": "11111111-1111-1111-1111-111111111111",
        "malformed": False,
        "metadata": {
            "task": assignment.task,
            "repository": assignment.repository,
            "base": assignment.base,
            "branch": assignment.branch,
            "invocation": assignment.invocation,
        },
        "outcome": {
            "exit_code": 0,
            "worktree_after": {"head": HEAD, "dirty": False},
        },
        "events": [{"type": "turn.started"}, {"type": "turn.completed"}],
    }


@pytest.fixture
def candidate(assignment, inspection):
    return candidate_from_dispatch(assignment, inspection)


@pytest.fixture
def pr(assignment):
    return Publication(
        number=215,
        repository=REPO,
        creator_id=CODER_BOT_ID,
        head_repository=REPO,
        branch=assignment.branch,
        base_branch="main",
        base_sha=BASE,
        head=HEAD,
        merge_sha=MERGE,
        state="open",
        draft=True,
        changed_paths=("src/example.py",),
        approved_changed_paths=("src/example.py",),
        diff_complete=True,
        task=assignment.task,
        notion_page=assignment.notion_page,
        tested_head=HEAD,
        handoff_status="PR_OPENED / CI_PENDING",
        local_verification="PASS",
        self_review_recorded=True,
        blockers=(),
    )


def run_for(assignment, event, sha, **changes):
    path, required = WORKFLOWS[assignment.repository]
    run = RunEvidence(
        repository=assignment.repository,
        workflow_path=path,
        event=event,
        branch=assignment.branch,
        head=HEAD,
        number=10 if event == "push" else 11,
        attempt=1,
        run_id=100 if event == "push" else 101,
        status="completed",
        conclusion="success",
        pr_number=None if event == "push" else 215,
        jobs=tuple(
            JobEvidence(name, "completed", "success", sha) for name in sorted(required)
        ),
        jobs_complete=True,
    )
    return replace(run, **changes)


@pytest.fixture
def runs(assignment):
    return run_for(assignment, "push", HEAD), run_for(assignment, "pull_request", MERGE)


def test_successful_process_reuses_existing_dispatch_evidence(candidate):
    assert candidate.head == HEAD


@pytest.mark.parametrize("code", [None, 1, -9, False, "0"])
def test_zero_exit_is_not_status_cli_exit(assignment, inspection, code):
    inspection["outcome"]["exit_code"] = code
    with pytest.raises(Reconcile, match="successful stopped"):
        candidate_from_dispatch(assignment, inspection)


def test_zero_exit_with_failed_turn_is_not_eligible(assignment, inspection):
    inspection["events"][-1]["type"] = "turn.failed"
    with pytest.raises(Reconcile, match="terminal turn"):
        candidate_from_dispatch(assignment, inspection)


@pytest.mark.parametrize("state", ["RUNNING", "AMBIGUOUS_RECONCILE"])
def test_running_or_ambiguous_dispatch_is_refused(assignment, inspection, state):
    inspection["state"] = state
    with pytest.raises(Reconcile):
        candidate_from_dispatch(assignment, inspection)


def test_stale_invocation_is_refused(assignment, inspection):
    inspection["metadata"]["invocation"] = "run-000002"
    with pytest.raises(Reconcile, match="current approved"):
        candidate_from_dispatch(assignment, inspection)


@pytest.mark.parametrize(
    "after", [{"head": HEAD, "dirty": True}, {"head": BASE, "dirty": False}, {}]
)
def test_unpublished_or_dirty_candidate_is_refused(assignment, inspection, after):
    inspection["outcome"]["worktree_after"] = after
    with pytest.raises(Reconcile, match="Clean changed"):
        candidate_from_dispatch(assignment, inspection)


def test_both_exact_events_are_required(candidate, pr, runs):
    assert evaluate_ci(candidate, pr, runs).verdict is Verdict.PASS
    assert evaluate_ci(candidate, pr, runs[:1]).verdict is Verdict.PENDING


@pytest.mark.parametrize(
    "change",
    [
        {"head": "d" * 40},
        {"creator_id": 1},
        {"draft": False},
        {"head_repository": "fork/agent-workflow"},
        {"base_sha": "invalid"},
        {"state": "closed"},
        {"diff_complete": False},
        {"changed_paths": ("src/unapproved.py",)},
        {"task": "OTHER"},
        {"tested_head": "d" * 40},
        {"local_verification": "NOT VERIFIED"},
        {"self_review_recorded": False},
        {"blockers": ("unresolved",)},
    ],
)
def test_publication_requires_matching_authority_and_handoff(
    candidate, pr, runs, change
):
    with pytest.raises(Reconcile):
        evaluate_ci(candidate, replace(pr, **change), runs)


def test_newer_pending_run_invalidates_older_success(candidate, pr, runs):
    rerun = replace(runs[0], attempt=2, status="in_progress", conclusion=None, jobs=())
    assert evaluate_ci(candidate, pr, (*runs, rerun)).verdict is Verdict.PENDING


def test_duplicate_current_run_is_ambiguous(candidate, pr, runs):
    with pytest.raises(Reconcile, match="Ambiguous"):
        evaluate_ci(candidate, pr, (*runs, runs[0]))


def test_old_head_cannot_supply_ci_evidence(candidate, pr, runs):
    stale = replace(runs[1], head="d" * 40)
    assert evaluate_ci(candidate, pr, (runs[0], stale)).verdict is Verdict.PENDING


def test_unrelated_pull_request_run_is_refused(candidate, pr, runs):
    with pytest.raises(Reconcile, match="associated"):
        evaluate_ci(candidate, pr, (runs[0], replace(runs[1], pr_number=None)))


def test_merge_ref_must_be_current_and_independently_proved(candidate, pr, runs):
    with pytest.raises(Reconcile, match="Actual tested commit"):
        evaluate_ci(candidate, replace(pr, merge_sha="d" * 40), runs)
    wrong = replace(
        runs[1], jobs=tuple(replace(job, tested_sha=HEAD) for job in runs[1].jobs)
    )
    with pytest.raises(Reconcile, match="Actual tested commit"):
        evaluate_ci(candidate, pr, (runs[0], wrong))


def test_missing_merge_ref_is_pending(candidate, pr, runs):
    assert (
        evaluate_ci(candidate, replace(pr, merge_sha=None), runs).verdict
        is Verdict.PENDING
    )


def test_missing_required_job_is_not_a_green_gate(candidate, pr, runs):
    incomplete = replace(runs[0], jobs=runs[0].jobs[:-1])
    with pytest.raises(Reconcile, match="Missing or duplicate"):
        evaluate_ci(candidate, pr, (incomplete, runs[1]))


def test_exact_failure_is_reported(candidate, pr, runs):
    failed = replace(
        runs[0],
        conclusion="failure",
        jobs=(replace(runs[0].jobs[0], conclusion="failure"), *runs[0].jobs[1:]),
    )
    result = evaluate_ci(candidate, pr, (failed, runs[1]))
    assert result.verdict is Verdict.FAIL
    assert result.runs[0].jobs[0].conclusion == "failure"


def test_cancelled_run_is_not_success(candidate, pr, runs):
    with pytest.raises(Reconcile, match="Unexpected"):
        evaluate_ci(candidate, pr, (replace(runs[0], conclusion="cancelled"), runs[1]))


def test_commander_uses_its_own_required_jobs(assignment, inspection, pr):
    repo = "builacviet/agent-dev-commander"
    assignment = replace(assignment, repository=repo)
    inspection["metadata"]["repository"] = repo
    candidate = candidate_from_dispatch(assignment, inspection)
    pr = replace(pr, repository=repo, head_repository=repo)
    runs = run_for(assignment, "push", HEAD), run_for(assignment, "pull_request", MERGE)
    assert evaluate_ci(candidate, pr, runs).verdict is Verdict.PASS


def test_moving_main_still_requires_complete_approved_scope(candidate, pr, runs):
    moved = replace(pr, base_sha="d" * 40)
    assert evaluate_ci(candidate, moved, runs).verdict is Verdict.PASS
    with pytest.raises(Reconcile, match="explicit approved paths"):
        evaluate_ci(candidate, replace(moved, approved_changed_paths=("extra",)), runs)


def test_checkpoint_launch_base_does_not_replace_scope_base(assignment, inspection):
    assignment = replace(assignment, launch_base="d" * 40)
    inspection["metadata"]["base"] = assignment.launch_base
    assert candidate_from_dispatch(assignment, inspection).assignment.base == BASE
