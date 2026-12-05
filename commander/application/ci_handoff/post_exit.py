"""Layer: Application.
Responsibility: Explicit opt-in post-exit observation, bounded polling and fresh handoff.
Dependencies: CI handoff and dispatch application contracts; standard library only.
"""

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from commander.application.ci_handoff.effects import CompleteHandoff, HandoffResult
from commander.application.ci_handoff.evidence import (
    Decision,
    EvidenceUnavailable,
    HandoffRequest,
    Outcome,
)
from commander.application.ci_handoff.policy import _typed, validate_request
from commander.application.ci_handoff.polling import PollHandoff
from commander.application.dispatch.execution import ExecutionResult
from commander.application.dispatch.preflight import VerifiedAssignment


@dataclass(frozen=True)
class HandoffPins:
    page: str
    revision: str
    revision_heading: str
    status_property: str
    workflow_id: int
    workflow_blob: str
    github_actor: int
    notion_actor: str


@dataclass(frozen=True)
class PostExitCandidate:
    """Independently authorized opt-in, never inferred from an exit or PR body."""

    assignment: VerifiedAssignment
    request: HandoffRequest
    pins: HandoffPins


class ICandidateSource(Protocol):
    def verify(
        self, assignment: VerifiedAssignment, result: ExecutionResult
    ) -> PostExitCandidate | None:
        """Verify explicit current opt-in and exact completed invocation/session.

        Must bind the persisted outcome/result to this assignment, independently
        authenticate complete Coder declarations/publication and reject supersession.
        None means no authority. Declarations are not independent verification.
        """
        ...


class ObservationPhase(StrEnum):
    POLLING = "polling"
    EFFECTS = "effects"
    COMPLETE = "complete"
    INCOMPLETE = "incomplete"


@dataclass(frozen=True)
class Observation:
    phase: ObservationPhase
    decision: Decision
    handoff: HandoffResult | None = None


class IObservationStore(Protocol):
    def verify_result(
        self, candidate: PostExitCandidate, result: ExecutionResult
    ) -> None:
        """Independently match the completed result to this exact invocation.

        Path interpretation and filesystem safety belong to the adapter. Refuse
        mismatches before observation writes or provider requests.
        """
        ...

    def load(self, candidate: PostExitCandidate) -> Observation | None:
        """Read only the latest exact invocation; reject unsafe/conflicting state."""
        ...

    def save(self, candidate: PostExitCandidate, observation: Observation) -> None:
        """Persist privately and atomically or refuse before further effects."""
        ...


@dataclass(frozen=True)
class PostExitResult:
    observation: Observation | None = None
    reason: str = "Disabled or no verified opt-in"


def validate_pins(pins: HandoffPins) -> None:
    uuid = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
    if (
        not _typed(pins, HandoffPins)
        or not re.fullmatch(uuid, pins.page)
        or not re.fullmatch(uuid, pins.notion_actor)
        or not re.fullmatch(r"[0-9a-f]{64}", pins.revision)
        or not re.fullmatch(r"[0-9a-f]{40}", pins.workflow_blob)
        or min(pins.github_actor, pins.workflow_id) <= 0
        or not 1 <= len(pins.revision_heading) <= 4096
        or not re.fullmatch(r"[A-Za-z0-9_%+=/-]{1,128}", pins.status_property)
    ):
        raise EvidenceUnavailable("Invalid independently verified handoff pins")


class PostExitHandoff:
    def __init__(
        self,
        candidates: ICandidateSource,
        pins: HandoffPins,
        poll: PollHandoff,
        complete: CompleteHandoff,
        observations: IObservationStore,
    ):
        validate_pins(pins)
        self.candidates, self.pins = candidates, pins
        self.poll, self.complete, self.observations = poll, complete, observations

    def execute(
        self, assignment: VerifiedAssignment, result: ExecutionResult
    ) -> PostExitResult:
        # Neither a success exit nor dispatcher status establishes eligibility.
        if (
            not _typed(assignment, VerifiedAssignment)
            or not _typed(result, ExecutionResult)
            or result.state != "STOPPED_RECONCILE"
            or result.exit_code != 0
            or result.task != assignment.binding.task
        ):
            return PostExitResult(reason="Execution is not eligible")
        observation = None
        candidate = None
        try:
            candidate = self.candidates.verify(assignment, result)
            if candidate is None:
                return PostExitResult()
            if not _typed(candidate, PostExitCandidate):
                raise EvidenceUnavailable("Malformed opt-in")
            validate_request(candidate.request)
            binding, assigned = candidate.request.binding, assignment.binding
            if (
                candidate.assignment != assignment
                or candidate.pins != self.pins
                or (binding.task, binding.repository, binding.branch)
                != (assigned.task, assigned.repository, assigned.branch)
                or candidate.request.base != assigned.base
                or (
                    assignment.session is not None
                    and binding.session != assignment.session
                )
            ):
                raise EvidenceUnavailable("Opt-in binding changed")
            self.observations.verify_result(candidate, result)
            self.observations.load(candidate)
            next_observation = Observation(
                ObservationPhase.POLLING, Decision(Outcome.PENDING, "Awaiting evidence")
            )
            # Establish writable observation before any polling or new effects.
            self.observations.save(candidate, next_observation)
            observation = next_observation
            decision = self.poll.execute(candidate.request)
            phase = (
                ObservationPhase.EFFECTS
                if decision.outcome in (Outcome.PASS, Outcome.FAIL)
                else ObservationPhase.INCOMPLETE
            )
            next_observation = Observation(phase, decision)
            self.observations.save(candidate, next_observation)
            observation = next_observation
            if phase is ObservationPhase.EFFECTS:
                # CompleteHandoff reads fresh evidence and reconciles its own journal.
                # A previous observation is never passed as proof or replay authority.
                handoff = self.complete.execute(
                    candidate.request, revision=candidate.pins.revision
                )
                next_observation = Observation(
                    ObservationPhase.COMPLETE
                    if handoff.event is not None
                    else ObservationPhase.INCOMPLETE,
                    handoff.decision,
                    handoff,
                )
                self.observations.save(candidate, next_observation)
                observation = next_observation
            return PostExitResult(observation, "Observation persisted")
        except (EvidenceUnavailable, ValueError, OSError):
            return PostExitResult(
                observation, "Observation or evidence requires reconciliation"
            )
        except (KeyboardInterrupt, InterruptedError):
            # PollHandoff/CompleteHandoff persist their typed interrupted results;
            # interruption at a persistence boundary leaves the prior safe record.
            return PostExitResult(observation, "Interrupted; reconcile durable state")
