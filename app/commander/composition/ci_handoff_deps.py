"""Layer: Composition.
Responsibility: Construct offline-injected post-exit dependencies; default disabled.
Dependencies: CI application contracts and existing CI infrastructure adapters.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from commander.application.ci_handoff.effects import CompleteHandoff
from commander.application.ci_handoff.evidence import EvidenceUnavailable
from commander.application.ci_handoff.polling import PollHandoff
from commander.application.ci_handoff.post_exit import (
    HandoffPins,
    ICandidateSource,
    PostExitHandoff,
    validate_pins,
)
from commander.application.dispatch.execution import ExecutionResult
from commander.application.dispatch.preflight import VerifiedAssignment
from commander.infrastructure.ci_handoff.github import (
    GitHubEvidenceReader,
    IRunEventSource,
    JobLogEventSource,
    WorkflowTrust,
)
from commander.infrastructure.ci_handoff.github_effects import GitHubEffects
from commander.infrastructure.ci_handoff.handoff_source import (
    AuthorizedHandoffSource,
    InvocationOptIn,
)
from commander.infrastructure.ci_handoff.identity import (
    GitHubIdentity,
    NotionIdentity,
    PermissionProfile,
)
from commander.infrastructure.ci_handoff.journal import (
    FileEffectScope,
    FileObservationStore,
)
from commander.infrastructure.ci_handoff.notion import NotionTaskReader
from commander.infrastructure.ci_handoff.notion_effects import NotionEffects
from commander.infrastructure.ci_handoff.reader import (
    EvidenceReader,
    IVerifiedHandoffSource,
)
from commander.infrastructure.ci_handoff.registry import RegistryReader
from commander.infrastructure.ci_handoff.transport import (
    GitHubEffectClient,
    GitHubReadClient,
    IHttpExchange,
    NotionEffectClient,
    NotionReadClient,
)


@dataclass(frozen=True)
class OfflineHandoffInputs:
    """Explicit injected dependencies, not an environment/live activation switch.

    This seam retains fake sources; credential isolation remains unverified.
    Caller supplies independently verified pins, sources and authenticated
    dedicated identities; this factory never authenticates or reads secrets.
    """

    root: Path
    pins: HandoffPins
    github: GitHubIdentity
    notion: NotionIdentity
    exchange: IHttpExchange
    candidates: ICandidateSource | None
    verified: IVerifiedHandoffSource | None
    events: IRunEventSource | None
    approved_blocks: frozenset[str] = frozenset()
    trusted_log_hosts: frozenset[str] = frozenset()


def post_exit_dependencies(
    inputs: OfflineHandoffInputs | None = None,
    *,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> PostExitHandoff | None:
    if inputs is None:
        return None
    if type(inputs) is not OfflineHandoffInputs:
        raise EvidenceUnavailable("Explicit trusted handoff inputs required")
    if any(
        source is None for source in (inputs.candidates, inputs.verified, inputs.events)
    ):
        return None
    pins = inputs.pins
    validate_pins(pins)
    if (
        type(inputs.github) is not GitHubIdentity
        or type(inputs.notion) is not NotionIdentity
        or inputs.github.bot_id != pins.github_actor
        or inputs.github.profile is not PermissionProfile.EFFECT
        or inputs.notion.bot_id != pins.notion_actor
        or inputs.notion.effect_page != pins.page
        or inputs.exchange is None
    ):
        raise EvidenceUnavailable("Pinned dedicated Automation identities required")
    github_client = GitHubReadClient(
        inputs.github,
        exchange=inputs.exchange,
        trusted_log_hosts=inputs.trusted_log_hosts,
        clock=monotonic,
    )
    notion_client = NotionReadClient(
        inputs.notion,
        page=pins.page,
        approved_blocks=inputs.approved_blocks,
        exchange=inputs.exchange,
        clock=monotonic,
    )
    reader = EvidenceReader(
        GitHubEvidenceReader(
            github_client,
            WorkflowTrust(pins.workflow_id, pins.workflow_blob),
            inputs.events,
        ),
        NotionTaskReader(
            notion_client,
            pins.page,
            revision_heading=pins.revision_heading,
            approved_digest=pins.revision,
            eligible_statuses=frozenset({"In Progress", "Review", "Blocked"}),
        ),
        RegistryReader(inputs.root),
        inputs.verified,
        monotonic,
    )
    github = GitHubEffects(
        GitHubEffectClient(inputs.github, exchange=inputs.exchange), clock=monotonic
    )
    notion = NotionEffects(
        NotionEffectClient(inputs.notion, page=pins.page, exchange=inputs.exchange),
        notion_client,
        revision_heading=pins.revision_heading,
        approved_digest=pins.revision,
        status_property=pins.status_property,
        clock=monotonic,
    )
    return PostExitHandoff(
        inputs.candidates,
        pins,
        PollHandoff(reader, monotonic, sleep),
        CompleteHandoff(reader, github, notion, FileEffectScope(inputs.root)),
        FileObservationStore(inputs.root),
    )


@dataclass(frozen=True)
class AuthorizedHandoffInputs:
    """Trusted explicit inputs; authentication belongs to the approved launcher.

    No env lookup, secret read, authentication or CLI activation. The launcher
    must separately prove credential/authority isolation before live use.
    Existing authenticate_github/authenticate_notion supply the provider inputs.
    """

    root: Path
    pins: HandoffPins
    opt_in: InvocationOptIn | None
    github: GitHubIdentity
    notion: NotionIdentity
    exchange: IHttpExchange
    approved_blocks: frozenset[str] = frozenset()
    trusted_log_hosts: frozenset[str] = frozenset()


def authorized_post_exit_dependencies(
    inputs: AuthorizedHandoffInputs | None = None,
    *,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> PostExitHandoff | None:
    if inputs is None:
        return None
    if type(inputs) is not AuthorizedHandoffInputs:
        raise EvidenceUnavailable("Explicit authorized handoff inputs required")
    if inputs.opt_in is None:
        return None
    # Construct only: eligible post-exit invocation is checked before any GET.
    pins = inputs.pins
    validate_pins(pins)
    events = JobLogEventSource()
    github = GitHubEvidenceReader(
        GitHubReadClient(
            inputs.github,
            exchange=inputs.exchange,
            trusted_log_hosts=inputs.trusted_log_hosts,
            clock=monotonic,
        ),
        WorkflowTrust(pins.workflow_id, pins.workflow_blob),
        events,
    )
    notion = NotionTaskReader(
        NotionReadClient(
            inputs.notion,
            page=pins.page,
            approved_blocks=inputs.approved_blocks,
            exchange=inputs.exchange,
            clock=monotonic,
        ),
        pins.page,
        revision_heading=pins.revision_heading,
        approved_digest=pins.revision,
        eligible_statuses=frozenset({"In Progress", "Review", "Blocked"}),
    )
    source = AuthorizedHandoffSource(
        inputs.root, pins, inputs.opt_in, github, notion, monotonic
    )
    return post_exit_dependencies(
        OfflineHandoffInputs(
            inputs.root,
            pins,
            inputs.github,
            inputs.notion,
            inputs.exchange,
            source,
            source,
            events,
            inputs.approved_blocks,
            inputs.trusted_log_hosts,
        ),
        monotonic=monotonic,
        sleep=sleep,
    )


class DeferredAuthorizedHandoff:
    """Compose per-invocation inputs only after dispatcher releases its locks.

    The supplied factory belongs to a separately verified trusted launcher.
    This adapter does not establish isolation or make environment variables
    an authorization source.
    """

    def __init__(
        self,
        inputs: Callable[
            [VerifiedAssignment, ExecutionResult], AuthorizedHandoffInputs | None
        ],
    ):
        self.inputs = inputs

    def execute(self, assignment: VerifiedAssignment, result: ExecutionResult):
        if (
            result.state != "STOPPED_RECONCILE"
            or result.exit_code != 0
            or result.task != assignment.binding.task
        ):
            return None
        inputs = self.inputs(assignment, result)
        if inputs is None:
            return None
        if type(inputs) is not AuthorizedHandoffInputs:
            raise EvidenceUnavailable("Explicit authorized handoff inputs required")
        if inputs.opt_in is None:
            return None
        if inputs.opt_in.assignment != assignment:
            raise EvidenceUnavailable("Assignment differs from operator opt-in")
        operation = authorized_post_exit_dependencies(inputs)
        if operation is not None:
            return operation.execute(assignment, result)
        return None
