"""Layer: Composition.
Responsibility: Construct status dependencies and expose legacy read compatibility.
Dependencies: application dispatch contracts and infrastructure reader.
"""

from pathlib import Path

from commander.application.dispatch.status import StatusUseCase
from commander.infrastructure.dispatch.invocation_reader import FileInvocationReader


def status_dependencies() -> tuple[StatusUseCase, dict[str, dict]]:
    reader = FileInvocationReader(
        Path.home() / ".local" / "state" / "commander-dispatch"
    )
    return StatusUseCase(reader), reader.legacy_records
