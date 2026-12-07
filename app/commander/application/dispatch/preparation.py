"""Layer: Application.
Responsibility: Bind an independently approved snapshot to a verified assignment.
Dependencies: dispatch application contracts and standard library.
"""

import re
from dataclasses import dataclass
from typing import Protocol

from commander.application.ci_handoff.evidence import EvidenceUnavailable
from commander.application.ci_handoff.post_exit import HandoffPins, validate_pins
from commander.application.dispatch.evidence import ReadRefusal
from commander.application.dispatch.preflight import (
    AssignmentBinding,
    AssignmentPreflight,
    AuthorizationEvidence,
    ResumeAssignment,
    StartAssignment,
    VerifiedAssignment,
)


@dataclass(frozen=True)
class ApprovedIntent:
    """Independently approved policy, without generated runtime artifacts."""

    task: str
    repository: str
    base: str
    branch: str
    model: str
    effort: str
    network: str
    reviewer: str
    operation: str
    session: str | None = None
    prior_invocation: str | None = None

    def matches(self, assignment: VerifiedAssignment) -> bool:
        binding = assignment.binding
        return self == ApprovedIntent(
            binding.task,
            binding.repository,
            binding.base,
            binding.branch,
            binding.model,
            binding.effort,
            binding.network,
            binding.reviewer,
            binding.operation,
            assignment.session,
            assignment.prior_invocation,
        )


@dataclass(frozen=True)
class RuntimeArtifacts:
    """Exact artifacts produced by trusted Commander orchestration, not Coder."""

    worktree: str
    prompt_sha256: str


def bind_runtime(
    intent: ApprovedIntent, artifacts: RuntimeArtifacts
) -> AuthorizationEvidence:
    if (
        type(intent) is not ApprovedIntent
        or type(artifacts) is not RuntimeArtifacts
        or type(artifacts.worktree) is not str
        or not artifacts.worktree
        or type(artifacts.prompt_sha256) is not str
        or not re.fullmatch(r"[0-9a-f]{64}", artifacts.prompt_sha256)
        or (
            intent.operation == "start"
            and (intent.session is not None or intent.prior_invocation is not None)
        )
    ):
        raise ReadRefusal("Trusted intent and runtime artifacts required")
    return AuthorizationEvidence(
        True,
        AssignmentBinding(
            intent.task,
            intent.repository,
            intent.base,
            intent.branch,
            artifacts.worktree,
            intent.model,
            intent.effort,
            intent.network,
            intent.reviewer,
            intent.operation,
            artifacts.prompt_sha256,
        ),
        intent.session,
        intent.prior_invocation,
    )


@dataclass(frozen=True)
class ApprovalSnapshot:
    """Trusted approval input supplied by the operator's approval authority."""

    task: str
    page: str
    revision: str
    base: str
    approved_intent: ApprovedIntent | None = None
    approved_blocks: frozenset[str] = frozenset()


class ICurrentApproval(Protocol):
    def current(self, task: str, page: str, revision: str) -> bool:
        """Compare the live contract and gate with the independently approved pin."""
        ...


def verify_approval(
    assignment: VerifiedAssignment,
    snapshot: ApprovalSnapshot,
    current: ICurrentApproval,
) -> None:
    """Refuse mismatched or stale approval before preparation effects."""
    if (
        type(assignment) is not VerifiedAssignment
        or type(snapshot) is not ApprovalSnapshot
        or type(snapshot.task) is not str
        or type(snapshot.page) is not str
        or type(snapshot.revision) is not str
        or type(snapshot.base) is not str
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}", snapshot.task)
        or not re.fullmatch(
            r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", snapshot.page
        )
        or not re.fullmatch(r"[0-9a-f]{64}", snapshot.revision)
        or not re.fullmatch(r"[0-9a-f]{40}", snapshot.base)
        or snapshot.task != assignment.binding.task
        or snapshot.base != assignment.binding.base
    ):
        raise ReadRefusal("Approval snapshot does not match assignment")
    if current.current(snapshot.task, snapshot.page, snapshot.revision) is not True:
        raise ReadRefusal("Approval snapshot is stale or unavailable")


@dataclass(frozen=True)
class PreparationSettings:
    """Shared non-secret policy; credentials remain in existing ENV/PEM mounts."""

    revision_heading: str
    status_property: str
    github_actor: int
    notion_actor: str
    trusted_log_hosts: frozenset[str] = frozenset()


@dataclass(frozen=True)
class PreparationMetadata:
    github_account_id: int
    github_repository_id: int
    workflow_id: int
    workflow_blob: str


class IPreparationMetadata(Protocol):
    def resolve(self, assignment: VerifiedAssignment) -> PreparationMetadata: ...


@dataclass(frozen=True)
class PreparedDispatch:
    assignment: VerifiedAssignment
    authorization: AuthorizationEvidence
    pins: HandoffPins
    metadata: PreparationMetadata
    approved_blocks: frozenset[str]
    trusted_log_hosts: frozenset[str]


class PrepareDispatch:
    """Read-only preparation; execution retains its own preflight and registry guards."""

    def __init__(
        self,
        preflight: AssignmentPreflight,
        snapshot: ApprovalSnapshot,
        approval: ICurrentApproval,
        metadata: IPreparationMetadata,
        settings: PreparationSettings,
    ):
        self.preflight, self.snapshot = preflight, snapshot
        self.approval, self.metadata, self.settings = approval, metadata, settings

    def execute(self, request: StartAssignment | ResumeAssignment) -> PreparedDispatch:
        snapshot, settings = self.snapshot, self.settings
        if (
            type(snapshot) is not ApprovalSnapshot
            or type(snapshot.approved_intent) is not ApprovedIntent
            or type(settings) is not PreparationSettings
        ):
            raise ReadRefusal("Trusted approval and shared settings required")
        assignment = self.preflight.execute(request)
        if assignment.binding.repository != "builacviet/agent-dev-commander":
            raise ReadRefusal("Automation requires Commander repository")
        if not snapshot.approved_intent.matches(assignment):
            raise ReadRefusal("Approval authorization does not match assignment")
        try:
            verify_approval(assignment, snapshot, self.approval)
            metadata = self.metadata.resolve(assignment)
            if type(metadata) is not PreparationMetadata or any(
                type(v) is not int or v <= 0
                for v in (
                    metadata.github_account_id,
                    metadata.github_repository_id,
                )
            ):
                raise ReadRefusal("Invalid preparation metadata")
            pins = HandoffPins(
                snapshot.page,
                snapshot.revision,
                settings.revision_heading,
                settings.status_property,
                metadata.workflow_id,
                metadata.workflow_blob,
                settings.github_actor,
                settings.notion_actor,
            )
            validate_pins(pins)
            if pins.github_actor in (352479980, 356641672):
                raise ReadRefusal("Dedicated Automation actor required")
            if type(snapshot.approved_blocks) is not frozenset or any(
                type(v) is not str
                or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", v)
                for v in snapshot.approved_blocks
            ):
                raise ReadRefusal("Invalid approved contract blocks")
            if type(settings.trusted_log_hosts) is not frozenset or any(
                type(v) is not str
                or not re.fullmatch(r"[a-z0-9]+(?:[.-][a-z0-9]+)*", v)
                or v in ("api.github.com", "api.notion.com")
                for v in settings.trusted_log_hosts
            ):
                raise ReadRefusal("Invalid trusted log hosts")
        except (EvidenceUnavailable, ValueError, TypeError):
            raise ReadRefusal("Preparation evidence unavailable or invalid") from None
        return PreparedDispatch(
            assignment,
            AuthorizationEvidence(
                True,
                assignment.binding,
                assignment.session,
                assignment.prior_invocation,
            ),
            pins,
            metadata,
            snapshot.approved_blocks,
            settings.trusted_log_hosts,
        )
