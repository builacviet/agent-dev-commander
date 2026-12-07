"""Layer: Composition.
Responsibility: Project typed preparation into the existing private manifest fields.
Dependencies: dispatch preparation result and standard library; no I/O.
"""

from dataclasses import asdict

from commander.application.dispatch.preparation import PreparedDispatch


def manifest_values(prepared: PreparedDispatch) -> dict:
    """Serialize deterministic preparation into the existing launcher contract."""
    return {
        "pins": asdict(prepared.pins),
        "github_account_id": prepared.metadata.github_account_id,
        "github_repository_id": prepared.metadata.github_repository_id,
        "approved_blocks": sorted(prepared.approved_blocks),
        "trusted_log_hosts": sorted(prepared.trusted_log_hosts),
    }
