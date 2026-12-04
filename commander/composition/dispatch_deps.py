"""Layer: Composition.
Responsibility: Construct dispatch readers/use cases and expose legacy read compatibility.
Dependencies: application dispatch contracts and infrastructure reader.
"""

from pathlib import Path

from commander.application.dispatch.execution import ResumeUseCase, StartUseCase
from commander.application.dispatch.preflight import AssignmentPreflight
from commander.application.dispatch.status import StatusUseCase
from commander.infrastructure.dispatch.assignment_reader import (
    FileAuthorizationReader,
    GitWorktreeReader,
)
from commander.infrastructure.dispatch.execution import FileExecutionScope
from commander.infrastructure.dispatch.invocation_reader import FileInvocationReader


def status_dependencies() -> tuple[StatusUseCase, dict[str, dict]]:
    reader = FileInvocationReader(
        Path.home() / ".local" / "state" / "commander-dispatch"
    )
    return StatusUseCase(reader), reader.legacy_records


def preflight_dependencies() -> AssignmentPreflight:
    return AssignmentPreflight(GitWorktreeReader(), FileAuthorizationReader())


def execution_dependencies() -> tuple[StartUseCase, ResumeUseCase]:
    preflight = preflight_dependencies()
    scope = FileExecutionScope()
    return StartUseCase(preflight, scope), ResumeUseCase(preflight, scope)
