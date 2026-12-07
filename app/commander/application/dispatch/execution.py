"""Layer: Application.
Responsibility: Start/resume eligibility, prior reconciliation and execution sequencing.
Dependencies: assignment preflight, typed invocation contracts and standard library.
"""

import hashlib
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol

from commander.application.ci_handoff.evidence import EvidenceUnavailable
from commander.application.dispatch.evidence import ReadRefusal
from commander.application.dispatch.preflight import (
    AssignmentPreflight,
    ResumeAssignment,
    StartAssignment,
    VerifiedAssignment,
)


@dataclass(frozen=True)
class PriorInvocation:
    invocation: str
    malformed: bool
    has_outcome: bool
    binding_matches: bool
    event_kinds: tuple[str, ...]
    threads_match: tuple[bool, ...]


@dataclass(frozen=True)
class ExecutionResult:
    task: str
    state: str
    change_evidence: str
    log_directory: str
    exit_code: int


@dataclass(frozen=True)
class ReceiptContextPins:
    page: str
    revision: str


class IPostExitHandoff(Protocol):
    def execute(
        self, assignment: VerifiedAssignment, result: ExecutionResult
    ) -> object:
        """Observe only after outcome persistence and release of execution locks."""
        ...


class IInvocationStore(Protocol):
    def history(self) -> tuple[str, ...]: ...
    def previous(
        self, invocation: str, assignment: VerifiedAssignment
    ) -> PriorInvocation: ...
    def create(
        self, assignment: VerifiedAssignment, prompt: str, version: str
    ) -> None: ...
    def receipt_prompt(self, prompt: str, pins: ReceiptContextPins) -> str: ...
    def finish(self, exit_code: int) -> None: ...
    def result(self, task: str, exit_code: int) -> ExecutionResult: ...


class IProcessRunner(Protocol):
    def version(self) -> tuple[int, str]: ...
    def prompt(self, reference: str) -> str: ...
    def run(self, assignment: VerifiedAssignment, prompt: str) -> int: ...


@dataclass(frozen=True)
class ExecutionResources:
    store: IInvocationStore
    runner: IProcessRunner


class IExecutionScope(Protocol):
    def acquire(
        self, assignment: VerifiedAssignment
    ) -> AbstractContextManager[ExecutionResources]: ...


def reconcile(previous: PriorInvocation) -> None:
    kinds = previous.event_kinds
    ends = [kind for kind in kinds if kind in ("turn.completed", "turn.failed")]
    if (
        previous.malformed
        or not previous.has_outcome
        or previous.threads_match != (True,)
        or len(ends) != 1
        or kinds.count("turn.started") != 1
        or kinds.index("thread.started") > kinds.index("turn.started")
        or kinds.index(ends[0]) < kinds.index("turn.started")
        or not previous.binding_matches
    ):
        raise ReadRefusal("Prior invocation requires manual reconciliation")


def _execute(
    assignment: VerifiedAssignment,
    prompt_reference: str,
    scope: IExecutionScope,
    post_exit: IPostExitHandoff | None = None,
) -> ExecutionResult:
    prepare = getattr(type(post_exit), "prepare_dispatch", None)
    pins = prepare(post_exit, assignment) if prepare is not None else None
    with scope.acquire(assignment) as resources:
        store, runner = resources.store, resources.runner
        runs = store.history()
        if assignment.session is None:
            if runs:
                raise ReadRefusal("Task already has invocation evidence")
        else:
            if not runs:
                raise ReadRefusal("No existing session")
            if assignment.prior_invocation != runs[-1]:
                raise ReadRefusal("Resume authorization is stale or already consumed")
            # History reads deliberately avoid the status liveness/lock probe.
            for previous in runs:
                reconcile(store.previous(previous, assignment))
        rc, version = runner.version()
        if rc or version != "codex-cli 0.174.0":
            raise ReadRefusal("Codex CLI version unavailable or mismatched")
        prompt = runner.prompt(prompt_reference)
        if (
            not prompt.strip()
            or prompt.startswith("-")
            or "\x00" in prompt
            or hashlib.sha256(prompt.encode()).hexdigest()
            != assignment.binding.prompt_sha256
        ):
            raise ReadRefusal("Invalid prompt")
        store.create(assignment, prompt, version)
        if pins is not None:
            prompt = store.receipt_prompt(prompt, pins)
        rc = runner.run(assignment, prompt)
        store.finish(rc)
    # Status inspection must occur after both locks have been released.
    result = store.result(assignment.binding.task, rc)
    if post_exit is not None:
        try:
            post_exit.execute(assignment, result)
        except (
            EvidenceUnavailable,
            ReadRefusal,
            OSError,
            ValueError,
            RuntimeError,
            KeyboardInterrupt,
        ):
            # Automation cannot change the completed Codex result or CLI contract.
            # Its durable observation/effect journal owns recovery evidence.
            return result
    return result


class StartUseCase:
    def __init__(
        self,
        preflight: AssignmentPreflight,
        scope: IExecutionScope,
        post_exit: IPostExitHandoff | None = None,
    ):
        self.preflight, self.scope, self.post_exit = preflight, scope, post_exit

    def execute(self, request: StartAssignment) -> ExecutionResult:
        if type(request) is not StartAssignment:
            raise ReadRefusal("Invalid start input")
        return _execute(
            self.preflight.execute(request), request.prompt, self.scope, self.post_exit
        )


class ResumeUseCase:
    def __init__(
        self,
        preflight: AssignmentPreflight,
        scope: IExecutionScope,
        post_exit: IPostExitHandoff | None = None,
    ):
        self.preflight, self.scope, self.post_exit = preflight, scope, post_exit

    def execute(self, request: ResumeAssignment) -> ExecutionResult:
        if type(request) is not ResumeAssignment:
            raise ReadRefusal("Invalid resume input")
        return _execute(
            self.preflight.execute(request), request.prompt, self.scope, self.post_exit
        )
