"""Deterministic CI handoff decisions; no credentials, API calls or mutations.

Adapters must establish the publication and tested-SHA evidence independently.
A successful decision is CI evidence, not approval of the Coder's implementation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

WORKFLOWS = {
    "builacviet/agent-workflow": (
        ".github/workflows/v1-ci.yml",
        frozenset(
            {
                "Python tests",
                "PostgreSQL Alembic migration",
                "PostgreSQL dev Compose smoke",
            }
        ),
    ),
    "builacviet/agent-dev-commander": (
        ".github/workflows/ci.yml",
        frozenset({"Commander checks", "Commander image smoke"}),
    ),
}
CODER_BOT_ID = 352479980


class Reconcile(RuntimeError):
    """Required evidence is missing, inconsistent or outside the assignment."""


class Verdict(StrEnum):
    PENDING = "CI_PENDING"
    PASS = "CI_PASS"
    FAIL = "CI_FAILED"


@dataclass(frozen=True)
class Assignment:
    """Operator-verified, current approved task and latest invocation."""

    task: str
    repository: str
    base: str
    branch: str
    invocation: str
    notion_page: str
    allowed_paths: frozenset[str]
    launch_base: str | None = None


@dataclass(frozen=True)
class Candidate:
    assignment: Assignment
    head: str


@dataclass(frozen=True)
class Publication:
    """Current GitHub PR plus complete diff and Coder handoff evidence.

    The adapter supplies the evidence from GitHub, not from an agent's final
    chat message. Handoff fields are Coder declarations, not independent proof
    of correctness.
    """

    number: int
    repository: str
    creator_id: int
    head_repository: str
    branch: str
    base_branch: str
    base_sha: str
    head: str
    merge_sha: str | None
    state: str
    draft: bool
    changed_paths: tuple[str, ...]
    diff_complete: bool
    task: str
    notion_page: str
    tested_head: str
    handoff_status: str
    local_verification: str
    self_review_recorded: bool
    blockers: tuple[str, ...]
    approved_changed_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class JobEvidence:
    name: str
    status: str
    conclusion: str | None
    # Actual checkout/tested SHA evidence, not Actions' head_sha metadata.
    tested_sha: str | None


@dataclass(frozen=True)
class RunEvidence:
    repository: str
    workflow_path: str
    event: str
    branch: str
    head: str
    number: int
    attempt: int
    run_id: int
    status: str
    conclusion: str | None
    # Independently established PR association; never infer from head alone.
    pr_number: int | None
    jobs: tuple[JobEvidence, ...]
    jobs_complete: bool


@dataclass(frozen=True)
class Decision:
    verdict: Verdict
    reason: str
    runs: tuple[RunEvidence, ...] = ()


def is_sha(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) is not None


def candidate_from_dispatch(assignment: Assignment, inspection: dict) -> Candidate:
    """Reuse codex_dispatch.inspect output, never the status command's exit."""

    if (
        assignment.repository not in WORKFLOWS
        or not is_sha(assignment.base)
        or not assignment.branch.startswith("codex/")
        or not assignment.allowed_paths
        or not re.fullmatch(r"[0-9a-f]{32}", assignment.notion_page)
        or (assignment.launch_base is not None and not is_sha(assignment.launch_base))
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}", assignment.task)
        or any(
            path.startswith(("/", ".git/")) or ".." in path.split("/") or "\\" in path
            for path in assignment.allowed_paths
        )
        or not re.fullmatch(r"run-[0-9]{6}", assignment.invocation)
    ):
        raise Reconcile("Invalid or incomplete assignment")
    metadata = inspection.get("metadata")
    outcome = inspection.get("outcome")
    if not isinstance(metadata, dict) or not isinstance(outcome, dict):
        raise Reconcile("Missing invocation or outcome")
    expected = {
        "task": assignment.task,
        "repository": assignment.repository,
        "base": assignment.launch_base or assignment.base,
        "branch": assignment.branch,
        "invocation": assignment.invocation,
    }
    if any(metadata.get(key) != value for key, value in expected.items()):
        raise Reconcile("Invocation does not match current approved assignment")
    if (
        inspection.get("state") != "STOPPED_RECONCILE"
        or inspection.get("malformed") is not False
        or not inspection.get("session")
        or type(outcome.get("exit_code")) is not int
        or outcome["exit_code"] != 0
    ):
        raise Reconcile("Codex did not establish a successful stopped invocation")
    events = inspection.get("events")
    if not isinstance(events, list) or any(not isinstance(row, dict) for row in events):
        raise Reconcile("Missing or malformed terminal event evidence")
    kinds = [row.get("type") for row in events]
    if (
        kinds.count("turn.completed") != 1
        or "turn.failed" in kinds
        or kinds.count("turn.started") != 1
        or kinds.index("turn.completed") < kinds.index("turn.started")
    ):
        raise Reconcile("Successful terminal turn is not established")
    after = outcome.get("worktree_after")
    if (
        not isinstance(after, dict)
        or after.get("dirty") is not False
        or not is_sha(after.get("head"))
        or after["head"] == assignment.base
    ):
        raise Reconcile("Clean changed candidate HEAD is not established")
    return Candidate(assignment, after["head"])


def verify_publication(candidate: Candidate, pr: Publication) -> None:
    """Reject stale, forked, unapproved or incomplete publication evidence."""

    assignment = candidate.assignment
    if (
        type(pr.number) is not int
        or pr.number <= 0
        or pr.repository != assignment.repository
        or pr.head_repository != assignment.repository
        or pr.creator_id != CODER_BOT_ID
        or pr.branch != assignment.branch
        or pr.base_branch != "main"
        or not is_sha(pr.base_sha)
        or pr.head != candidate.head
        or pr.state != "open"
        or pr.draft is not True
    ):
        raise Reconcile("Current Draft PR does not match the authorized candidate")
    if (
        pr.diff_complete is not True
        or not pr.changed_paths
        or len(set(pr.changed_paths)) != len(pr.changed_paths)
        or not set(pr.changed_paths).issubset(assignment.allowed_paths)
        or not pr.approved_changed_paths
        or not set(pr.approved_changed_paths).issubset(assignment.allowed_paths)
    ):
        raise Reconcile("Complete diff is not within the explicit approved paths")
    if (
        pr.task != assignment.task
        or pr.notion_page != assignment.notion_page
        or pr.tested_head != candidate.head
        or pr.handoff_status != "PR_OPENED / CI_PENDING"
        or pr.local_verification != "PASS"
        or pr.self_review_recorded is not True
        or pr.blockers
    ):
        raise Reconcile("Missing, stale or blocked Coder handoff")


def latest_run(
    candidate: Candidate, event: str, runs: tuple[RunEvidence, ...]
) -> RunEvidence | None:
    assignment = candidate.assignment
    path, _ = WORKFLOWS[assignment.repository]
    eligible = [
        run
        for run in runs
        if run.repository == assignment.repository
        and run.workflow_path == path
        and run.event == event
        and run.branch == assignment.branch
        and run.head == candidate.head
    ]
    if not eligible:
        return None
    if any(
        type(value) is not int or value <= 0
        for run in eligible
        for value in (run.number, run.attempt, run.run_id)
    ):
        raise Reconcile("Invalid workflow run identity")
    newest = max((run.number, run.attempt) for run in eligible)
    selected = [run for run in eligible if (run.number, run.attempt) == newest]
    if len(selected) != 1:
        raise Reconcile("Ambiguous latest workflow run")
    return selected[0]


def check_run(
    run: RunEvidence,
    expected_sha: str,
    required_jobs: frozenset[str],
) -> Verdict:
    if run.status != "completed":
        return Verdict.PENDING
    if run.jobs_complete is not True:
        raise Reconcile("Incomplete required job evidence")
    jobs = [job for job in run.jobs if job.name in required_jobs]
    if len(jobs) != len(required_jobs) or {job.name for job in jobs} != required_jobs:
        raise Reconcile("Missing or duplicate required jobs")
    if any(job.tested_sha != expected_sha for job in jobs):
        raise Reconcile(
            "Actual tested commit is not established for every required job"
        )
    if any(job.status != "completed" for job in jobs):
        return Verdict.PENDING
    if run.conclusion == "success" and all(job.conclusion == "success" for job in jobs):
        return Verdict.PASS
    if run.conclusion == "failure" and any(job.conclusion == "failure" for job in jobs):
        return Verdict.FAIL
    raise Reconcile("Unexpected workflow or required job conclusion")


def evaluate_ci(
    candidate: Candidate,
    pr: Publication,
    runs: tuple[RunEvidence, ...],
) -> Decision:
    """Evaluate current exact-HEAD push and exact current PR merge-ref evidence.

    The adapter must recheck the current assignment, PR and HEAD immediately
    before each external write. This pure function never writes or retries.
    """

    verify_publication(candidate, pr)
    _, required_jobs = WORKFLOWS[candidate.assignment.repository]
    push = latest_run(candidate, "push", runs)
    merge = latest_run(candidate, "pull_request", runs)
    if push is None or merge is None:
        return Decision(
            Verdict.PENDING, "Both required workflow events are not available"
        )
    if push.status != "completed" or merge.status != "completed":
        return Decision(
            Verdict.PENDING, "Required workflow events are not terminal", (push, merge)
        )
    if push.pr_number is not None or merge.pr_number != pr.number:
        raise Reconcile("Workflow event is not associated with the expected PR")
    if not is_sha(pr.merge_sha):
        return Decision(Verdict.PENDING, "Current merge-ref SHA is unavailable")
    if pr.merge_sha == candidate.head:
        raise Reconcile("PR merge-ref must be verified separately from push HEAD")
    push_verdict = check_run(push, candidate.head, required_jobs)
    merge_verdict = check_run(merge, pr.merge_sha, required_jobs)
    selected = (push, merge)
    if Verdict.PENDING in (push_verdict, merge_verdict):
        return Decision(
            Verdict.PENDING, "Required workflow events are not terminal", selected
        )
    if Verdict.FAIL in (push_verdict, merge_verdict):
        return Decision(Verdict.FAIL, "Required CI job failed", selected)
    return Decision(
        Verdict.PASS, "Both exact required workflow events passed", selected
    )
