"""Layer: Composition.
Responsibility: Construct dispatch readers/use cases and expose legacy read compatibility.
Dependencies: application dispatch contracts and infrastructure reader.
"""

from pathlib import Path

from commander.application.dispatch.execution import (
    IPostExitHandoff,
    ResumeUseCase,
    StartUseCase,
)
from commander.application.dispatch.preflight import AssignmentPreflight
from commander.application.dispatch.status import StatusUseCase
from commander.infrastructure.dispatch.assignment_reader import (
    FileAuthorizationReader,
    GitWorktreeReader,
)
from commander.infrastructure.dispatch.execution import FileExecutionScope
from commander.infrastructure.dispatch.invocation_reader import FileInvocationReader
from commander.infrastructure.dispatch.receipt_context import receipt_context


def status_dependencies() -> tuple[StatusUseCase, dict[str, dict]]:
    reader = FileInvocationReader(
        Path.home() / ".local" / "state" / "commander-dispatch"
    )
    return StatusUseCase(reader), reader.legacy_records


def preflight_dependencies() -> AssignmentPreflight:
    return AssignmentPreflight(GitWorktreeReader(), FileAuthorizationReader())


def execution_dependencies(
    post_exit: IPostExitHandoff | None = None,
) -> tuple[StartUseCase, ResumeUseCase]:
    preflight = preflight_dependencies()
    scope = FileExecutionScope()
    return StartUseCase(preflight, scope, post_exit), ResumeUseCase(
        preflight, scope, post_exit
    )


def receipt_context_for(task: str, invocation: str) -> dict:
    root = Path.home() / ".local" / "state" / "commander-dispatch"
    return receipt_context(root, task, invocation)
