"""Layer: Composition.
Responsibility: Wire deterministic preparation without CLI or live Automation activation.
Dependencies: dispatch application use case and existing provider/assignment adapters.
"""

import time

from commander.application.dispatch.evidence import ReadRefusal
from commander.application.dispatch.preflight import (
    AssignmentPreflight,
    AuthorizationEvidence,
    VerifiedAssignment,
)
from commander.application.dispatch.preparation import (
    ApprovalSnapshot,
    PreparationSettings,
    PrepareDispatch,
)
from commander.infrastructure.ci_handoff.notion import ApprovedContractReader
from commander.infrastructure.ci_handoff.transport import NotionReadClient
from commander.infrastructure.dispatch.assignment_reader import GitWorktreeReader
from commander.infrastructure.dispatch.preparation import (
    GitHubPreparationMetadata,
    PreparationGitHubClient,
    SnapshotAuthorizationReader,
)


def preparation_dependencies(
    snapshot: ApprovalSnapshot,
    settings: PreparationSettings,
    *,
    github,
    notion,
    exchange,
    monotonic=time.monotonic,
) -> PrepareDispatch:
    """Inject existing authenticated read identities; never pre-authenticate Automation.

    Snapshot authority must come from the trusted operator/approval producer.
    Caller invokes execute(request), then may pass manifest_values(result) to
    write_manifest. Execution still uses the unchanged dispatch entry points.
    """
    if (
        type(snapshot) is not ApprovalSnapshot
        or type(settings) is not PreparationSettings
    ):
        raise ReadRefusal("Trusted snapshot and shared preparation settings required")
    if type(snapshot.approved_assignment) is not VerifiedAssignment:
        raise ReadRefusal("Independently approved assignment required")
    approved = snapshot.approved_assignment
    authorization = AuthorizationEvidence(
        True, approved.binding, approved.session, approved.prior_invocation
    )
    notion_client = NotionReadClient(
        notion,
        page=snapshot.page,
        approved_blocks=snapshot.approved_blocks,
        exchange=exchange,
        clock=monotonic,
    )
    return PrepareDispatch(
        AssignmentPreflight(
            GitWorktreeReader(), SnapshotAuthorizationReader(authorization)
        ),
        snapshot,
        ApprovedContractReader(
            notion_client, heading=settings.revision_heading, monotonic=monotonic
        ),
        GitHubPreparationMetadata(
            PreparationGitHubClient(github, exchange, monotonic), monotonic
        ),
        settings,
    )
