"""Layer: Composition.
Responsibility: Construct offline-injected post-exit dependencies; default disabled.
Dependencies: CI application contracts and existing CI infrastructure adapters.
"""

import json
import os
import re
import stat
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
from commander.application.dispatch.evidence import ReadRefusal
from commander.application.dispatch.execution import ExecutionResult, ReceiptContextPins
from commander.application.dispatch.preflight import VerifiedAssignment
from commander.infrastructure.ci_handoff import decode_json, object_value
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
    AutomationGitHubConfig,
    GitHubIdentity,
    NotionIdentity,
    PermissionProfile,
    authenticate_github,
    authenticate_notion,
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
    HttpsExchange,
    IHttpExchange,
    NotionEffectClient,
    NotionReadClient,
)
from commander.infrastructure.dispatch.execution import authority_record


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
    must satisfy the separately approved pilot trust model before live use.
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
        validate_assignment: Callable[[VerifiedAssignment], None] | None = None,
    ):
        self.inputs = inputs
        self.validate_assignment = validate_assignment
        self.receipt_pins = None

    def prepare_dispatch(self, assignment: VerifiedAssignment):
        if self.validate_assignment is not None:
            self.validate_assignment(assignment)
        return self.receipt_pins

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


def launcher(reference: str | None) -> DeferredAuthorizedHandoff | None:
    """Snapshot explicit local operator authority before running Codex.

    Same-UID pilot trusts the Coder; this is not an OS isolation boundary.
    No provider access until a successful, locally verified invocation.
    """
    if reference is None:
        return None
    try:
        path = Path(reference).absolute()
        if path.resolve(strict=True) != path:
            raise ValueError
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_mode & 0o077
            ):
                raise ValueError
            data = stream.read(65537)
        if len(data) > 65536:
            raise ValueError
        manifest = object_value(decode_json(data))
        if set(manifest) != {
            "assignment",
            "pins",
            "github_account_id",
            "github_repository_id",
            "approved_blocks",
            "trusted_log_hosts",
        }:
            raise ValueError
        authority = object_value(manifest["assignment"])
        pins = HandoffPins(**object_value(manifest["pins"]))
        validate_pins(pins)
        if pins.github_actor in (352479980, 356641672):
            raise ValueError

        def strings(key):
            values = manifest[key]
            if type(values) is not list or any(
                type(v) is not str or not v for v in values
            ):
                raise ValueError
            return frozenset(values)

        blocks = strings("approved_blocks")
        hosts = strings("trusted_log_hosts")
        account_id = manifest["github_account_id"]
        repository_id = manifest["github_repository_id"]
        if any(type(v) is not int or v <= 0 for v in (account_id, repository_id)):
            raise ValueError
    except (OSError, ValueError, TypeError, EvidenceUnavailable):
        raise ReadRefusal("Invalid explicit Automation authorization") from None

    def validate_assignment(assignment):
        if assignment.binding.repository != "builacviet/agent-dev-commander":
            raise ReadRefusal("Automation requires Commander repository")
        expected = authority_record(assignment)
        if authority != expected or any(
            type(authority[k]) is not type(v) for k, v in expected.items()
        ):
            raise ReadRefusal("Automation authorization assignment mismatch")

    def inputs(assignment, result):
        validate_assignment(assignment)
        root = Path.home() / ".local" / "state" / "commander-dispatch"
        observation = RegistryReader(root).completed(assignment, result)
        if not re.fullmatch(r"[0-9a-f]{40}", observation.head):
            raise EvidenceUnavailable("Invalid completed HEAD")
        try:
            config = AutomationGitHubConfig(
                int(os.environ["GITHUB_AUTOMATION_APP_ID"]),
                int(os.environ["GITHUB_AUTOMATION_INSTALLATION_ID"]),
                account_id,
                "builacviet",
                assignment.binding.repository,
                repository_id,
                "builacviet-wfc-automation",
                pins.github_actor,
                Path(os.environ["GITHUB_AUTOMATION_PEM_PATH"]),
            )
            token = os.environ["NOTION_AUTOMATION_TOKEN"]
        except (KeyError, ValueError):
            raise EvidenceUnavailable(
                "Dedicated Automation configuration unavailable"
            ) from None
        exchange = HttpsExchange()
        github = authenticate_github(
            config, timeout=15, profile=PermissionProfile.EFFECT, exchange=exchange
        )
        notion = authenticate_notion(
            token,
            expected_bot_id=pins.notion_actor,
            timeout=15,
            exchange=exchange,
            effect_page=pins.page,
        )
        return AuthorizedHandoffInputs(
            root,
            pins,
            InvocationOptIn(
                assignment,
                observation.binding,
                observation.head,
                352479980,
                "builacviet-wfc-coder[bot]",
            ),
            github,
            notion,
            exchange,
            blocks,
            hosts,
        )

    hook = DeferredAuthorizedHandoff(inputs, validate_assignment)
    hook.receipt_pins = ReceiptContextPins(pins.page, pins.revision)
    return hook


def prepare_manifest(
    assignment: VerifiedAssignment, inputs_path: str, destination: str
):
    """Prepare a fresh private manifest from preflight and independently pinned inputs."""
    if assignment.binding.repository != "builacviet/agent-dev-commander":
        raise ReadRefusal("Automation requires Commander repository")
    try:
        source = Path(inputs_path).absolute()
        target = Path(destination).absolute()
        if (
            source.resolve(strict=True) != source
            or target.parent.resolve(strict=True) != target.parent
        ):
            raise ValueError
        worktree = Path(assignment.binding.worktree).resolve(strict=True)
        if target == worktree or worktree in target.parents:
            raise ValueError
        fd = os.open(source, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_mode & 0o077
            ):
                raise ValueError
            data = stream.read(65537)
        if len(data) > 65536:
            raise ValueError
        values = object_value(decode_json(data))
        if set(values) != {
            "pins",
            "github_account_id",
            "github_repository_id",
            "approved_blocks",
            "trusted_log_hosts",
        }:
            raise ValueError
        write_manifest(assignment, values, destination)
    except (OSError, ValueError, TypeError, EvidenceUnavailable):
        raise ReadRefusal("Cannot prepare explicit Automation authorization") from None


def write_manifest(assignment: VerifiedAssignment, values: dict, destination: str):
    """Shared exclusive private publication, always validated by the existing launcher."""
    if assignment.binding.repository != "builacviet/agent-dev-commander":
        raise ReadRefusal("Automation requires Commander repository")
    try:
        target = Path(destination).absolute()
        if target.parent.resolve(strict=True) != target.parent:
            raise ValueError
        worktree = Path(assignment.binding.worktree).resolve(strict=True)
        if target == worktree or worktree in target.parents:
            raise ValueError
        if type(values) is not dict or set(values) != {
            "pins",
            "github_account_id",
            "github_repository_id",
            "approved_blocks",
            "trusted_log_hosts",
        }:
            raise ValueError
        manifest = {"assignment": authority_record(assignment), **values}
        fd = os.open(
            target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(manifest, stream, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            launcher(str(target))
        except BaseException:
            target.unlink(missing_ok=True)
            raise
    except (OSError, ValueError, TypeError, EvidenceUnavailable):
        raise ReadRefusal("Cannot prepare explicit Automation authorization") from None
