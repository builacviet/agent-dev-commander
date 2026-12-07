"""Layer: Composition.
Responsibility: Wire explicit operator inputs to preparation and legacy startup adapters.
Dependencies: dispatch application, existing authentication and infrastructure adapters.
"""

import os
import time
from contextlib import contextmanager
from pathlib import Path

from commander.application.dispatch.one_command import OneCommandDispatch
from commander.application.dispatch.preparation import (
    ApprovalSnapshot,
    PreparationSettings,
)
from commander.composition.preparation_deps import preparation_dependencies
from commander.composition.preparation_manifest import manifest_values
from commander.infrastructure.ci_handoff.identity import (
    AutomationGitHubConfig,
    authenticate_github,
    authenticate_notion,
)
from commander.infrastructure.ci_handoff.notion import ApprovedContractReader
from commander.infrastructure.ci_handoff.transport import (
    HttpsExchange,
    NotionReadClient,
)
from commander.infrastructure.dispatch.one_command import (
    GitStartWorkspace,
    LegacyStartupLauncher,
    read_operator_inputs,
)


def one_command_dependencies(
    snapshot: ApprovalSnapshot,
    settings: PreparationSettings,
    *,
    checkout,
    worktree,
    artifacts,
    github,
    notion,
    exchange,
):
    from commander.composition.ci_handoff_deps import write_manifest

    approval = ApprovedContractReader(
        NotionReadClient(
            notion,
            page=snapshot.page,
            approved_blocks=snapshot.approved_blocks,
            exchange=exchange,
            clock=time.monotonic,
        ),
        heading=settings.revision_heading,
        monotonic=time.monotonic,
    )

    def prepare(snapshot, settings, artifacts):
        return preparation_dependencies(
            snapshot,
            settings,
            artifacts=artifacts,
            github=github,
            notion=notion,
            exchange=exchange,
        )

    def publish(prepared, destination):
        write_manifest(prepared.assignment, manifest_values(prepared), destination)

    return OneCommandDispatch(
        approval,
        GitStartWorkspace(checkout, worktree, artifacts),
        prepare,
        publish,
        LegacyStartupLauncher(
            Path(__file__).resolve().parents[2] / "scripts/codex_dispatch.py",
            Path.home() / ".local/state/commander-dispatch",
        ),
    )


@contextmanager
def operator_inputs(snapshot_path, settings_path):
    """Existing explicit same-UID authority and credential configuration, no live opt-in by default.

    Private files do not authenticate an issuer. Only the trusted operator may
    supply this entry point, just as with the existing launcher manifest.
    Shared identity pins are existing deployment settings, never task metadata
    collected by TL. No token or PEM is stored in either JSON input.
    """
    inputs = read_operator_inputs(snapshot_path, settings_path)
    snapshot, settings = inputs.snapshot, inputs.settings
    exchange = HttpsExchange()
    github = authenticate_github(
        AutomationGitHubConfig(
            int(os.environ["GITHUB_AUTOMATION_APP_ID"]),
            int(os.environ["GITHUB_AUTOMATION_INSTALLATION_ID"]),
            inputs.account_id,
            "builacviet",
            "builacviet/agent-dev-commander",
            inputs.repository_id,
            "builacviet-wfc-automation",
            settings.github_actor,
            Path(os.environ["GITHUB_AUTOMATION_PEM_PATH"]),
        ),
        timeout=15,
        exchange=exchange,
    )
    notion = authenticate_notion(
        os.environ["NOTION_AUTOMATION_TOKEN"],
        expected_bot_id=settings.notion_actor,
        timeout=15,
        exchange=exchange,
    )
    yield snapshot, settings, github, notion, exchange
