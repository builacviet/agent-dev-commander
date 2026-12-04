"""Layer: Application.
Responsibility: Start/resume eligibility, prior reconciliation and execution sequencing.
Dependencies: assignment preflight, typed invocation contracts and standard library.
"""

import hashlib
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol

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


class IInvocationStore(Protocol):
    def history(self) -> tuple[str, ...]: ...
    def previous(
        self, invocation: str, assignment: VerifiedAssignment
    ) -> PriorInvocation: ...
    def create(
        self, assignment: VerifiedAssignment, prompt: str, version: str
    ) -> None: ...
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
    assignment: VerifiedAssignment, prompt_reference: str, scope: IExecutionScope
) -> ExecutionResult:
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
        rc = runner.run(assignment, prompt)
        store.finish(rc)
    # Status inspection must occur after both locks have been released.
    return store.result(assignment.binding.task, rc)


class StartUseCase:
    def __init__(self, preflight: AssignmentPreflight, scope: IExecutionScope):
        self.preflight, self.scope = preflight, scope

    def execute(self, request: StartAssignment) -> ExecutionResult:
        if type(request) is not StartAssignment:
            raise ReadRefusal("Invalid start input")
        return _execute(self.preflight.execute(request), request.prompt, self.scope)


class ResumeUseCase:
    def __init__(self, preflight: AssignmentPreflight, scope: IExecutionScope):
        self.preflight, self.scope = preflight, scope

    def execute(self, request: ResumeAssignment) -> ExecutionResult:
        if type(request) is not ResumeAssignment:
            raise ReadRefusal("Invalid resume input")
        return _execute(self.preflight.execute(request), request.prompt, self.scope)
