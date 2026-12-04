"""Layer: Composition.
Responsibility: Construct status dependencies and expose legacy read compatibility.
Dependencies: application dispatch contracts and infrastructure reader.
"""

from pathlib import Path

from commander.application.dispatch.status import StatusUseCase
from commander.infrastructure.dispatch.invocation_reader import FileInvocationReader


def status_use_case() -> StatusUseCase:
    return StatusUseCase(
        FileInvocationReader(Path.home() / ".local" / "state" / "commander-dispatch")
    )
