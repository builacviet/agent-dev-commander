"""Layer: Application.
Responsibility: Ordered handoff effects, fresh eligibility and conservative recovery.
Dependencies: CI evidence/decision policy and Python standard library only.
"""

import hashlib
import re
from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from commander.application.ci_handoff.evidence import (
    Decision,
    EvidenceUnavailable,
    HandoffRequest,
    IEvidenceReader,
    InvalidInput,
    Outcome,
    Run,
)
from commander.application.ci_handoff.policy import _typed, decide, validate_request


class ReconciliationRequired(EvidenceUnavailable):
    """Evidence or an earlier effect needs independent reconciliation."""


class HandoffEvent(StrEnum):
    READY_FOR_TL_REVIEW = "READY_FOR_TL_REVIEW"
    CI_FAILED = "CI_FAILED"


class Step(StrEnum):
    READY = "ready"
    GITHUB_COMMENT = "github_comment"
    STATUS = "status"
    NOTION_COMMENT = "notion_comment"


class Phase(StrEnum):
    INTENT = "intent"
    DONE = "done"


@dataclass(frozen=True)
class HandoffResult:
    decision: Decision
    event: HandoffEvent | None = None
    reason: str = "Effects incomplete"


@dataclass(frozen=True)
class TaskState:
    page: str
    revision: str
    status_property: str
    status: str


@dataclass(frozen=True)
class ReadyState:
    node_id: str
    draft: bool


@dataclass(frozen=True)
class EffectPlan:
    request: HandoffRequest
    revision: str
    page: str
    status_property: str
    node_id: str
    github_actor: int
    notion_actor: str
    run: Run
    verdict: Outcome

    @property
    def status(self) -> str:
        return "Review" if self.verdict is Outcome.PASS else "Blocked"

    @property
    def event(self) -> HandoffEvent:
        return (
            HandoffEvent.READY_FOR_TL_REVIEW
            if self.verdict is Outcome.PASS
            else HandoffEvent.CI_FAILED
        )

    @property
    def steps(self) -> tuple[Step, ...]:
        return ((Step.READY,) if self.verdict is Outcome.PASS else ()) + (
            Step.GITHUB_COMMENT,
            Step.STATUS,
            Step.NOTION_COMMENT,
        )


@dataclass(frozen=True)
class Progress:
    step: Step
    phase: Phase


@dataclass(frozen=True)
class Notice:
    marker: str
    body: str


def notices(plan: EffectPlan) -> tuple[Notice, Notice]:
    """Stable notices bind the full typed evidence, contract and both actors."""
    marker = "commander-ci-handoff:" + hashlib.sha256(repr(plan).encode()).hexdigest()
    request, run = plan.request, plan.run
    pr = f"https://github.com/{request.binding.repository}/pull/{request.pr}"
    ci = f"https://github.com/{request.binding.repository}/actions/runs/{run.id}/attempts/{run.attempt}"
    routing = f"{request.binding.task} {pr}\nHEAD {request.head}\n{ci}"
    details = "\n".join(
        f"{job.key}: {job.name}: {job.state}; checkout {job.checkout_sha} {job.checkout_ref}"
        for job in run.jobs
        if job.key in ("checks", "image-smoke")
    )
    github = Notice(
        marker,
        f"CI {plan.verdict}\n{routing}\nRepository {request.binding.repository}\n"
        "Local checks/self-review: authenticated Coder declaration; TL review pending.\n"
        f"Base {request.base}\nRun {run.id} attempt {run.attempt}; "
        f"{run.event}/{run.action}; tested merge {run.tested_merge}\n{details}\n"
        f"<!-- {marker} -->",
    )
    notion = Notice(marker, f"{plan.event} {routing}\n{marker}")
    if len(github.body) > 65536 or len(notion.body) > 2000:
        raise ReconciliationRequired("Handoff notice exceeds provider limits")
    return github, notion


class IGitHubEffects(Protocol):
    @property
    def actor(self) -> int: ...

    def observe(self, request: HandoffRequest, *, timeout: float) -> ReadyState: ...

    def ready(self, plan: EffectPlan, *, timeout: float) -> None: ...

    def find_notice(
        self, plan: EffectPlan, notice: Notice, *, timeout: float
    ) -> bool: ...

    def comment(self, plan: EffectPlan, notice: Notice, *, timeout: float) -> None: ...


class INotionEffects(Protocol):
    @property
    def actor(self) -> str: ...

    def observe(self, request: HandoffRequest, *, timeout: float) -> TaskState:
        """Verify pinned current contract, Owner Gate, task identity and Status."""
        ...

    def set_status(self, plan: EffectPlan, *, timeout: float) -> None: ...

    def find_notice(
        self, plan: EffectPlan, notice: Notice, *, timeout: float
    ) -> bool: ...

    def comment(self, plan: EffectPlan, notice: Notice, *, timeout: float) -> None: ...


class IEffectJournal(Protocol):
    def load(self, plan: EffectPlan) -> tuple[Progress, ...]: ...

    def record(self, step: Step, phase: Phase) -> None: ...


class IEffectScope(Protocol):
    def acquire(
        self, request: HandoffRequest
    ) -> AbstractContextManager[IEffectJournal]:
        """Nonblocking registry→task serialization; no polling or sleeping."""
        ...


def validate_progress(plan: EffectPlan, progress: tuple[Progress, ...]) -> None:
    if (
        type(progress) is not tuple
        or len(progress) > len(plan.steps)
        or any(not _typed(item, Progress) for item in progress)
        or tuple(item.step for item in progress) != plan.steps[: len(progress)]
        or any(item.phase is not Phase.DONE for item in progress[:-1])
    ):
        raise ReconciliationRequired("Malformed or out-of-order effect journal")


class CompleteHandoff:
    def __init__(
        self,
        reader: IEvidenceReader,
        github: IGitHubEffects,
        notion: INotionEffects,
        scope: IEffectScope,
    ):
        self.reader, self.github, self.notion, self.scope = (
            reader,
            github,
            notion,
            scope,
        )

    def execute(self, request: HandoffRequest, *, revision: str) -> HandoffResult:
        validate_request(request)
        if type(revision) is not str or not re.fullmatch(r"[0-9a-f]{64}", revision):
            raise InvalidInput("Pinned approved contract revision required")
        decision = Decision(Outcome.UNAVAILABLE, "Evidence unavailable")
        try:
            # No polling under effect locks. A nonterminal decision never opens a journal.
            snapshot = self.reader.read(request, timeout=15)
            decision = decide(request, snapshot)
            if decision.outcome not in (Outcome.PASS, Outcome.FAIL):
                return HandoffResult(decision, reason="CI is not terminal and eligible")
            task = self.notion.observe(request, timeout=15)
            ready = self.github.observe(request, timeout=15)
            if (
                not _typed(task, TaskState)
                or not _typed(ready, ReadyState)
                or task.revision != revision
                or type(self.github.actor) is not int
                or self.github.actor <= 0
                or type(self.notion.actor) is not str
                or not re.fullmatch(
                    r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", self.notion.actor
                )
                or not re.fullmatch(
                    r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", task.page
                )
                or not 1 <= len(task.status_property) <= 128
                or not re.fullmatch(r"[A-Za-z0-9_+=/-]{1,200}", ready.node_id)
            ):
                raise ReconciliationRequired("Effect identity or revision mismatch")
            run = next(
                run
                for run in snapshot.runs
                if (run.id, run.attempt) == (decision.run_id, decision.attempt)
            )
            plan = EffectPlan(
                request,
                revision,
                task.page,
                task.status_property,
                ready.node_id,
                self.github.actor,
                self.notion.actor,
                run,
                decision.outcome,
            )
            github_notice, notion_notice = notices(plan)

            def recheck(phases):
                current = self.reader.read(request, timeout=15)
                if decide(request, current) != decision or plan.run not in current.runs:
                    raise ReconciliationRequired("Handoff evidence changed")
                observed = self.notion.observe(request, timeout=15)
                if not _typed(observed, TaskState) or (
                    observed.page,
                    observed.revision,
                    observed.status_property,
                ) != (plan.page, plan.revision, plan.status_property):
                    raise ReconciliationRequired("Task identity or contract changed")
                allowed = {"In Progress"}
                if Step.STATUS in phases:
                    allowed.add(plan.status)
                if phases.get(Step.STATUS) is Phase.DONE:
                    allowed = {plan.status}
                if observed.status not in allowed:
                    raise ReconciliationRequired("Task status is ineligible")
                pr = self.github.observe(request, timeout=15)
                if not _typed(pr, ReadyState) or pr.node_id != plan.node_id:
                    raise ReconciliationRequired("PR node identity changed")
                if phases.get(Step.READY) is Phase.DONE and pr.draft:
                    raise ReconciliationRequired("Verified Ready state reverted")
                for completed, provider, notice in (
                    (Step.GITHUB_COMMENT, self.github, github_notice),
                    (Step.NOTION_COMMENT, self.notion, notion_notice),
                ):
                    if phases.get(completed) is Phase.DONE and not provider.find_notice(
                        plan, notice, timeout=15
                    ):
                        raise ReconciliationRequired(
                            "Preceding verified notice disappeared"
                        )
                return observed, pr

            for step in plan.steps:
                with self.scope.acquire(request) as journal:
                    progress = journal.load(plan)
                    validate_progress(plan, progress)
                    phases = {item.step: item.phase for item in progress}
                    task, pr = recheck(phases)
                    if step is Step.READY:
                        applied = not pr.draft
                    elif step is Step.STATUS:
                        applied = task.status == plan.status
                    else:
                        provider, notice = (
                            (self.github, github_notice)
                            if step is Step.GITHUB_COMMENT
                            else (self.notion, notion_notice)
                        )
                        applied = provider.find_notice(plan, notice, timeout=15)
                    if not applied:
                        if step in phases:
                            raise ReconciliationRequired(
                                "Prior effect unproved; never replay intent"
                            )
                        journal.record(step, Phase.INTENT)
                        phases[step] = Phase.INTENT
                        # Recheck after durable intent and immediately before the mutation.
                        task, pr = recheck(phases)
                        if step is Step.READY:
                            if not pr.draft:
                                raise ReconciliationRequired("PR changed after intent")
                            self.github.ready(plan, timeout=15)
                        elif step is Step.STATUS:
                            if task.status != "In Progress":
                                raise ReconciliationRequired(
                                    "Task changed after intent"
                                )
                            self.notion.set_status(plan, timeout=15)
                        else:
                            provider.comment(plan, notice, timeout=15)
                        task, pr = recheck(phases)
                        if step is Step.READY:
                            applied = not pr.draft
                        elif step is Step.STATUS:
                            applied = task.status == plan.status
                        else:
                            applied = provider.find_notice(plan, notice, timeout=15)
                        if not applied:
                            raise ReconciliationRequired("Effect read-back unproved")
                    # An already-ready PR or existing exact notice is safely adopted.
                    if step not in phases:
                        journal.record(step, Phase.INTENT)
                    journal.record(step, Phase.DONE)
                    phases[step] = Phase.DONE
            with self.scope.acquire(request) as journal:
                progress = journal.load(plan)
                validate_progress(plan, progress)
                if tuple(item.step for item in progress) != plan.steps or any(
                    item.phase is not Phase.DONE for item in progress
                ):
                    raise ReconciliationRequired("Incomplete handoff journal")
                recheck({item.step: item.phase for item in progress})
                return HandoffResult(
                    decision, plan.event, "All applicable effects verified"
                )
        except ReconciliationRequired:
            return HandoffResult(decision, reason="Independent reconciliation required")
        except EvidenceUnavailable:
            return HandoffResult(
                decision, reason="Effect evidence unavailable; reconcile before retry"
            )
        except (KeyboardInterrupt, InterruptedError):
            return HandoffResult(
                decision, reason="Effects interrupted; reconcile before retry"
            )
