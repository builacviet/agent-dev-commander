"""Layer: Application.
Responsibility: Fail-closed eligibility and Commander PR-only CI decisions.
Dependencies: feature-local typed evidence and Python standard library.
"""

import re
from dataclasses import fields, is_dataclass
from types import UnionType
from typing import get_args, get_origin

from commander.application.ci_handoff.evidence import (
    Decision,
    Declaration,
    HandoffRequest,
    InvalidInput,
    Outcome,
    Snapshot,
    State,
)

REPOSITORY = "builacviet/agent-dev-commander"
WORKFLOW = ".github/workflows/ci.yml"
REQUIRED_JOBS = {"checks": "Commander checks", "image-smoke": "Commander image smoke"}


def _typed(value: object, expected: type) -> bool:
    """Check the closed evidence DTO tree, including bool/int and enum identity.

    Dataclass annotations alone do not validate directly supplied Python inputs.
    This feature uses only concrete scalars, dataclasses, unions and tuples.
    """
    origin, args = get_origin(expected), get_args(expected)
    if origin is UnionType:
        return any(_typed(value, option) for option in args)
    if origin is tuple:
        return type(value) is tuple and all(_typed(item, args[0]) for item in value)
    if type(value) is not expected:
        return False
    return not is_dataclass(value) or all(
        _typed(getattr(value, field.name), field.type) for field in fields(value)
    )


def _sha(value: str) -> bool:
    return re.fullmatch(r"[0-9a-f]{40}", value) is not None


def validate_request(request: HandoffRequest) -> None:
    if not _typed(request, HandoffRequest):
        raise InvalidInput("Invalid handoff request shape")
    binding = request.binding
    if (
        binding.repository != REPOSITORY
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}", binding.task)
        or not re.fullmatch(r"codex/[A-Za-z0-9][A-Za-z0-9._-]{0,100}", binding.branch)
        or any(
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,200}", value)
            for value in (binding.session, binding.invocation)
        )
        or request.pr <= 0
        or not _sha(request.head)
        or not _sha(request.base)
        or request.head == request.base
    ):
        raise InvalidInput("Invalid or unsupported handoff binding")


def decide(request: HandoffRequest, snapshot: Snapshot) -> Decision:
    validate_request(request)
    if not _typed(snapshot, Snapshot):
        return Decision(Outcome.RECONCILE, "Malformed evidence")
    invocation, local, publication, pr = (
        snapshot.invocation,
        snapshot.local,
        snapshot.publication,
        snapshot.pr,
    )
    if (
        not invocation.authorization_current
        or invocation.binding != request.binding
        or invocation.latest_authorized != request.binding
        or invocation.terminal is not State.SUCCESS
        or invocation.exit_code != 0
    ):
        return Decision(Outcome.RECONCILE, "Invocation is ineligible or superseded")
    if (
        local.binding != request.binding
        or local.head != request.head
        or not local.clean
        or not local.complete
        or local.checks is not Declaration.COMPLETE
        or local.self_review is not Declaration.COMPLETE
        or publication.binding != request.binding
        or publication.pr != request.pr
        or publication.head != request.head
        or not publication.confirmed
    ):
        return Decision(Outcome.RECONCILE, "Incomplete local handoff or publication")
    if (
        pr.repository != request.binding.repository
        or pr.number != request.pr
        or pr.branch != request.binding.branch
        or pr.head != request.head
        or pr.base != request.base
        or pr.target != "main"
        or not pr.open
    ):
        return Decision(Outcome.RECONCILE, "PR identity, HEAD or current base changed")
    if not snapshot.runs_complete:
        return Decision(Outcome.RECONCILE, "Incomplete workflow run inventory")
    if not snapshot.runs:
        return Decision(Outcome.PENDING, "No CI run observed")

    # Never select a successful historical attempt over a newer pending,
    # cancelled or malformed attempt. Conflicting identities are ambiguous.
    numbers, identities, attempts = {}, {}, set()
    for run in snapshot.runs:
        if (
            min(run.id, run.number, run.attempt) <= 0
            or numbers.setdefault(run.number, run.id) != run.id
            or identities.setdefault(run.id, run.number) != run.number
            or (run.id, run.attempt) in attempts
        ):
            return Decision(Outcome.RECONCILE, "Ambiguous run or attempt identity")
        attempts.add((run.id, run.attempt))
    run = max(snapshot.runs, key=lambda item: (item.number, item.attempt))

    def result(outcome: Outcome, reason: str) -> Decision:
        return Decision(outcome, reason, run.id, run.attempt, run.tested_merge)

    absent = run.pr == 0 and run.base == "" and run.action == ""
    if (
        run.repository != REPOSITORY
        or (not absent and run.pr != request.pr)
        or run.head != request.head
        or (not absent and run.base != request.base)
        or run.workflow != WORKFLOW
        or run.event != "pull_request"
        or (not absent and run.action not in ("opened", "reopened", "synchronize"))
        or not run.trusted_workflow
    ):
        return result(Outcome.RECONCILE, "Wrong or stale workflow provenance")
    if run.state in (State.CANCELLED, State.AMBIGUOUS):
        return result(Outcome.RECONCILE, "Run cancelled or ambiguous")
    if run.tested_merge is None:
        if run.merge_parents:
            return result(Outcome.RECONCILE, "Parents without tested merge")
    elif (
        not _sha(run.tested_merge)
        or run.tested_merge in (request.head, request.base)
        or run.merge_parents != (request.base, request.head)
    ):
        return result(Outcome.RECONCILE, "Invalid tested synthetic merge or parents")
    required = {}
    for job in run.jobs:
        if job.key in REQUIRED_JOBS:
            if job.key in required or job.name != REQUIRED_JOBS[job.key]:
                return result(Outcome.RECONCILE, "Ambiguous required job identity")
            required[job.key] = job
        elif job.name in REQUIRED_JOBS.values():
            return result(Outcome.RECONCILE, "Conflicting required job key")
    for job in required.values():
        if job.run_id != run.id or job.attempt != run.attempt:
            return result(Outcome.RECONCILE, "Required job belongs to another attempt")
        if job.state in (State.CANCELLED, State.AMBIGUOUS):
            return result(Outcome.RECONCILE, "Required job cancelled or ambiguous")
        if job.state is not State.PENDING and (
            run.tested_merge is None
            or job.checkout_sha != run.tested_merge
            or job.checkout_ref != f"refs/pull/{request.pr}/merge"
        ):
            return result(Outcome.RECONCILE, "Required job checkout not proven")
        if job.state is State.PENDING and (
            job.checkout_sha not in (None, run.tested_merge)
            or job.checkout_ref not in (None, f"refs/pull/{request.pr}/merge")
        ):
            return result(Outcome.RECONCILE, "Conflicting pending checkout")
    states = tuple(job.state for job in required.values())
    if absent and any(job.state is not State.PENDING for job in required.values()):
        return result(Outcome.RECONCILE, "Completed job lacks event proof")
    if run.state is State.PENDING:
        return result(Outcome.PENDING, "Run still pending")
    if absent or run.tested_merge is None:
        return result(Outcome.RECONCILE, "Missing terminal provenance")
    if len(required) != len(REQUIRED_JOBS) or State.PENDING in states:
        return result(Outcome.RECONCILE, "Incomplete terminal job inventory")
    if run.state is State.FAILURE and State.FAILURE in states:
        return result(Outcome.FAIL, "Exact required job failure")
    if run.state is State.SUCCESS and all(state is State.SUCCESS for state in states):
        return result(Outcome.PASS, "Both required jobs passed on exact merge")
    return result(Outcome.RECONCILE, "Run and required job conclusions conflict")
