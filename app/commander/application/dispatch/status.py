"""Layer: Application.
Responsibility: Validate and interpret status evidence without I/O.
Dependencies: dispatch evidence and telemetry contracts.
"""

import re
from dataclasses import dataclass

from commander.application.dispatch.evidence import (
    IInvocationReader,
    InvocationEvidence,
    InvocationState,
    ReadRefusal,
    WorktreeComparison,
)
from commander.application.dispatch.telemetry import UsageSummary, summarize_usage


@dataclass(frozen=True)
class InvocationResult:
    state: InvocationState
    session: str | None
    change_evidence: str


def change_evidence(evidence: WorktreeComparison | None) -> str:
    if (
        evidence is None
        or not evidence.heads_present
        or evidence.before_dirty is None
        or evidence.after_dirty is None
    ):
        return "unknown"
    if not evidence.heads_match or evidence.before_dirty != evidence.after_dirty:
        return "changed"
    return "unknown" if evidence.before_dirty else "unchanged"


def interpret(evidence: InvocationEvidence) -> InvocationResult:
    threads = [e.thread for e in evidence.events if e.kind == "thread.started"]
    valid_thread = (
        len(threads) == 1
        and isinstance(threads[0], str)
        and bool(
            re.fullmatch(
                r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
                threads[0],
            )
        )
    )
    if evidence.invalid_expected_session or (
        evidence.expected_session and threads != [evidence.expected_session]
    ):
        valid_thread = False
    types = [e.kind for e in evidence.events]
    ordered = (
        valid_thread
        and types.count("turn.started") == 1
        and types.index("thread.started") < types.index("turn.started")
    )
    ends = [kind for kind in types if kind in ("turn.completed", "turn.failed")]
    progress = ordered and any(
        kind in ("item.started", "item.updated", "item.completed")
        for kind in types[types.index("turn.started") + 1 :]
    )
    if evidence.live and ordered and progress and not ends and not evidence.malformed:
        state = InvocationState.RUNNING
    elif evidence.live:
        state = InvocationState.STARTING
    elif (
        evidence.has_outcome
        and ordered
        and len(ends) == 1
        and not evidence.malformed
        and types.index(ends[0]) > types.index("turn.started")
    ):
        state = InvocationState.STOPPED
    else:
        state = InvocationState.AMBIGUOUS
    return InvocationResult(
        state,
        threads[0] if valid_thread else None,
        change_evidence(evidence.worktree),
    )


@dataclass(frozen=True)
class StatusRequest:
    task: str


@dataclass(frozen=True)
class StatusResult:
    task: str
    invocation: InvocationResult
    exit_code: int | None
    log_directory: str
    usage: UsageSummary
    invocation_id: str


class StatusUseCase:
    def __init__(self, reader: IInvocationReader):
        self.reader = reader

    def execute(self, request: StatusRequest) -> StatusResult:
        if not isinstance(request.task, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}", request.task
        ):
            raise ReadRefusal("Invalid task ID")
        evidence = self.reader.read_task(request.task)
        if not evidence.invocations:
            raise ReadRefusal("No invocation evidence")
        latest = evidence.invocations[-1]
        return StatusResult(
            request.task,
            interpret(latest),
            latest.exit_code,
            evidence.log_directory,
            summarize_usage(evidence.invocations),
            latest.invocation,
        )
