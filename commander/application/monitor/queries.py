"""Layer: Application.
Responsibility: Typed Monitor queries, history ordering and read-only observation policy.
Dependencies: shared application telemetry/evidence and standard library.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Literal, Protocol

from commander.application.ci_handoff.evidence import Outcome
from commander.application.ci_handoff.post_exit import Observation, ObservationPhase
from commander.application.dispatch.evidence import (
    EventEvidence,
    InvocationEvidence,
    UsageValues,
)
from commander.application.dispatch.telemetry import summarize_usage

ACTIVITY_LIMIT = 150


@dataclass(frozen=True)
class Lifecycle:
    """Recorded local evidence, never a fresh external status or check verdict."""

    status: str = "Unknown"
    phase: str | None = None
    ci_outcome: str | None = None
    handoff: str | None = None
    observed_at: datetime | None = None
    pr_url: str | None = None
    head: str | None = None
    reason: str = "No recorded Automation evidence"
    local_checks: str = "Unknown"
    required_jobs: None = None
    ci_wait_seconds: None = None
    last_poll_at: None = None
    tl_review: str = "Unknown"
    owner_merge: str = "Unknown"


def recorded_lifecycle(
    observation: Observation, observed_at: datetime, pr_url: str, head: str
) -> Lifecycle:
    decision = observation.decision
    status = {
        Outcome.PENDING: "CI pending (recorded)",
        Outcome.PASS: "CI PASS (recorded)",
        Outcome.FAIL: "CI FAIL (recorded)",
        Outcome.TIMEOUT: "CI wait timed out (recorded)",
        Outcome.INTERRUPTED: "Interrupted (recorded)",
        Outcome.RECONCILE: "Reconcile (recorded)",
        Outcome.UNAVAILABLE: "Evidence unavailable (recorded)",
    }[decision.outcome]
    if observation.phase is ObservationPhase.COMPLETE:
        status = (
            "Ready for TL review (recorded)"
            if decision.outcome is Outcome.PASS
            else "Blocked by CI failure (recorded)"
        )
    elif observation.phase is ObservationPhase.INCOMPLETE:
        status += " / handoff incomplete"
    return Lifecycle(
        status=status,
        phase=observation.phase.value,
        ci_outcome=decision.outcome.value,
        handoff=observation.handoff.event.value
        if observation.handoff and observation.handoff.event
        else None,
        observed_at=observed_at,
        pr_url=pr_url,
        head=head,
        reason=observation.handoff.reason if observation.handoff else decision.reason,
    )


@dataclass(frozen=True)
class Metadata:
    task: str
    run: str
    model: str
    effort: str
    started_at: datetime | None
    latest: bool | None = None
    invocation_state: str = "Unknown - reconcile"
    lifecycle: Lifecycle = Lifecycle()


@dataclass(frozen=True)
class ActivityRow:
    kind: Literal["event", "agent", "command", "file", "final"]
    text: str
    output: str | None = None
    status: str | None = None


@dataclass(frozen=True)
class MonitorEvent:
    telemetry: EventEvidence
    summary: str
    tool_start: bool
    activity: ActivityRow | None = None
    identity: str | None = None


@dataclass(frozen=True)
class DetailRequest:
    task: str
    run: str
    activity: bool = False


def validate_selection(request: DetailRequest) -> None:
    if (
        not isinstance(request.task, str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}", request.task)
        or not isinstance(request.run, str)
        or not re.fullmatch(r"run-[0-9]{6}", request.run)
        or type(request.activity) is not bool
    ):
        raise ValueError("invalid selection")


@dataclass(frozen=True)
class DetailEvidence:
    metadata: Metadata
    events: tuple[MonitorEvent, ...]
    partial: bool
    exit_code: int | None
    process_active: bool
    ended_at: datetime | None
    final: str = ""


@dataclass(frozen=True)
class DetailResult:
    metadata: Metadata
    state: str
    exit_code: int | None
    duration_seconds: int | None
    partial: bool
    event_count: int
    tool_starts: int
    usage: UsageValues
    events: tuple[str, ...]
    activity: tuple[ActivityRow, ...] | None


class IMonitorReader(Protocol):
    def read_history(self) -> tuple[Metadata, ...]: ...
    def read_detail(self, request: DetailRequest) -> DetailEvidence: ...


class HistoryQuery:
    def __init__(self, reader: IMonitorReader):
        self.reader = reader

    def execute(self) -> tuple[Metadata, ...]:
        # Sort by the canonical timestamp string, as the original API did.
        return tuple(
            sorted(
                self.reader.read_history(),
                key=lambda meta: (
                    meta.started_at.isoformat() if meta.started_at else "",
                    meta.task,
                    meta.run,
                ),
                reverse=True,
            )[:200]
        )


def activity_rows(
    events: tuple[MonitorEvent, ...], final: str = ""
) -> tuple[ActivityRow, ...]:
    rows: list[ActivityRow] = []
    positions = {}
    turn = 0
    for event in events:
        if event.telemetry.kind == "turn.started":
            turn += 1
        row = event.activity
        if row is None:
            continue
        key = (turn, row.kind, event.identity) if event.identity is not None else None
        if key is not None and key in positions:
            old = rows[positions[key]]
            rows[positions[key]] = replace(
                row, text=row.text or old.text, output=row.output or old.output
            )
        elif row.text or row.output or row.kind == "command":
            if key is not None:
                positions[key] = len(rows)
            rows.append(row)
    if final:
        index = next(
            (i for i in range(len(rows) - 1, -1, -1) if rows[i].kind == "agent"), None
        )
        if index is not None and rows[index].text.strip() == final.strip():
            rows[index] = replace(rows[index], kind="final")
        else:
            rows.append(ActivityRow("final", final))
    return tuple(rows[-ACTIVITY_LIMIT:])


class DetailQuery:
    def __init__(
        self,
        reader: IMonitorReader,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self.reader = reader
        self.now = now

    def execute(self, request: DetailRequest) -> DetailResult:
        validate_selection(request)
        evidence = self.reader.read_detail(request)
        meta = evidence.metadata
        end = evidence.ended_at or (self.now() if evidence.process_active else None)
        duration = (
            max(0, int((end - meta.started_at).total_seconds()))
            if end and meta.started_at
            else None
        )
        completed = any(
            e.telemetry.kind in ("turn.completed", "turn.failed")
            for e in evidence.events
        )
        if evidence.process_active:
            state = "Process active (not reconciled)"
        elif evidence.exit_code is not None and completed and not evidence.partial:
            state = "Stopped - reconcile"
        else:
            state = "Unknown - reconcile"
        usage = summarize_usage(
            (
                InvocationEvidence(
                    meta.run,
                    meta.model,
                    meta.effort,
                    None,
                    tuple(e.telemetry for e in evidence.events),
                    evidence.partial,
                ),
            )
        ).total
        return DetailResult(
            meta,
            state,
            evidence.exit_code,
            duration,
            evidence.partial,
            len(evidence.events),
            sum(e.tool_start for e in evidence.events),
            usage,
            tuple(e.summary for e in evidence.events[-150:]),
            activity_rows(evidence.events, evidence.final)
            if request.activity
            else None,
        )
