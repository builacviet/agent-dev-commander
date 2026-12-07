"""Layer: Application.
Responsibility: Orchestrate approved start preparation and report bounded startup evidence.
Dependencies: dispatch application contracts and standard library.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, Protocol

from commander.application.ci_handoff.evidence import EvidenceUnavailable
from commander.application.dispatch.evidence import ReadRefusal
from commander.application.dispatch.preflight import StartAssignment, VerifiedAssignment
from commander.application.dispatch.preparation import (
    ApprovalSnapshot,
    ApprovedIntent,
    ICurrentApproval,
    PreparationSettings,
    PreparedDispatch,
    PrepareDispatch,
    RuntimeArtifacts,
    bind_runtime,
    verify_approval,
)


@dataclass(frozen=True)
class StartupSummary:
    task: str
    status: Literal["starting", "running", "stopped", "refused"]
    invocation: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class MaterializedStart:
    request: StartAssignment
    artifacts: RuntimeArtifacts
    manifest: str


class IStartWorkspace(Protocol):
    def create(self, snapshot: ApprovalSnapshot) -> MaterializedStart: ...


class IStartupLauncher(Protocol):
    def start(
        self, materialized: MaterializedStart, assignment: VerifiedAssignment
    ) -> StartupSummary: ...


class OneCommandDispatch:
    def __init__(
        self,
        approval: ICurrentApproval,
        workspace: IStartWorkspace,
        prepare: Callable[
            [ApprovalSnapshot, PreparationSettings, RuntimeArtifacts], PrepareDispatch
        ],
        publish_manifest: Callable[[PreparedDispatch, str], None],
        launcher: IStartupLauncher,
    ):
        self.approval, self.workspace = approval, workspace
        self.prepare, self.publish_manifest = prepare, publish_manifest
        self.launcher = launcher

    def execute(
        self, snapshot: ApprovalSnapshot, settings: PreparationSettings
    ) -> StartupSummary:
        task = snapshot.task if type(snapshot) is ApprovalSnapshot else "unknown"
        try:
            if (
                type(snapshot) is not ApprovalSnapshot
                or type(snapshot.approved_intent) is not ApprovedIntent
                or type(settings) is not PreparationSettings
            ):
                raise ReadRefusal("Trusted approval and shared settings required")
            intent = snapshot.approved_intent
            if (
                any(
                    type(value) is not str
                    for value in (
                        intent.task,
                        intent.repository,
                        intent.base,
                        intent.branch,
                        intent.model,
                        intent.effort,
                        intent.network,
                        intent.reviewer,
                        intent.operation,
                    )
                )
                or not re.fullmatch(r"codex/[A-Za-z0-9._/-]+", intent.branch)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}", intent.model)
                or intent.effort
                not in (
                    "none",
                    "minimal",
                    "low",
                    "medium",
                    "high",
                    "xhigh",
                    "max",
                    "ultra",
                )
                or intent.network not in ("true", "false")
                or intent.reviewer != "auto_review"
                or intent.operation != "start"
                or intent.session is not None
                or intent.prior_invocation is not None
                or intent.repository != "builacviet/agent-dev-commander"
                or intent.task != snapshot.task
                or intent.base != snapshot.base
            ):
                raise ReadRefusal("Approved start intent required")
            # Validate approval before any Git or artifact effects. The real
            # assignment will be checked again by LEAN-01 and the legacy launcher.
            binding = bind_runtime(intent, RuntimeArtifacts("pending", "0" * 64))
            verify_approval(
                VerifiedAssignment(binding.binding), snapshot, self.approval
            )
            materialized = self.workspace.create(snapshot)
            prepared = self.prepare(snapshot, settings, materialized.artifacts).execute(
                materialized.request
            )
            self.publish_manifest(prepared, materialized.manifest)
            verify_approval(prepared.assignment, snapshot, self.approval)
            return self.launcher.start(materialized, prepared.assignment)
        except (ReadRefusal, EvidenceUnavailable, OSError, ValueError, TypeError):
            # Provider/process messages can contain credentials or contract text.
            # Never echo them through the startup JSON boundary.
            return StartupSummary(
                task, "refused", error="Dispatch preparation or startup refused"
            )
