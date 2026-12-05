"""Layer: Application.
Responsibility: Typed evidence and semantic read contract for offline CI handoff.
Dependencies: Python standard library only.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class InvalidInput(ValueError):
    """The directly callable use case received an invalid request or settings."""


class EvidenceUnavailable(Exception):
    """A reader could not obtain evidence; provider details must be sanitized."""


class TransientReadError(EvidenceUnavailable):
    """A bounded read may be retried without any external mutation."""


class State(StrEnum):
    PENDING = "PENDING"
    SUCCESS = "SUCCESS"
    FAILURE = "FAILURE"
    CANCELLED = "CANCELLED"
    AMBIGUOUS = "AMBIGUOUS"


class Outcome(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    PENDING = "PENDING"
    TIMEOUT = "TIMEOUT"
    RECONCILE = "RECONCILE"
    UNAVAILABLE = "UNAVAILABLE"
    INTERRUPTED = "INTERRUPTED"


@dataclass(frozen=True)
class Binding:
    task: str
    repository: str
    branch: str
    session: str
    invocation: str


@dataclass(frozen=True)
class HandoffRequest:
    binding: Binding
    pr: int
    head: str
    base: str


@dataclass(frozen=True)
class Invocation:
    binding: Binding
    latest_authorized: Binding
    authorization_current: bool
    terminal: State
    exit_code: int | None


@dataclass(frozen=True)
class LocalHandoff:
    """Verified local evidence, not values parsed from a Coder success message.

    A future reader must establish complete AC/local-check evidence for this
    exact binding and candidate; exit zero is not verification or acceptance.
    """

    binding: Binding
    head: str
    clean: bool
    complete: bool
    verification: State
    acceptance: State


@dataclass(frozen=True)
class Publication:
    binding: Binding
    pr: int
    head: str
    confirmed: bool


@dataclass(frozen=True)
class PullRequest:
    """Current PR identity; base is the freshly read target branch tip."""

    repository: str
    number: int
    branch: str
    head: str
    target: str
    base: str
    open: bool


@dataclass(frozen=True)
class Job:
    run_id: int
    attempt: int
    key: str
    name: str
    state: State
    checkout_sha: str | None
    checkout_ref: str | None


@dataclass(frozen=True)
class JobStep:
    number: int
    name: str
    state: State


@dataclass(frozen=True)
class CompletedJobEvidence:
    """Already bounded, complete log and metadata from one required job read."""

    id: int
    run_id: int
    attempt: int
    name: str
    steps: tuple[JobStep, ...]
    log: bytes


@dataclass(frozen=True)
class Run:
    id: int
    number: int
    attempt: int
    repository: str
    pr: int
    head: str
    base: str
    workflow: str
    event: str
    action: str
    trusted_workflow: bool
    state: State
    tested_merge: str | None
    # Git commit parent order is base first, PR head second.
    merge_parents: tuple[str, ...]
    jobs: tuple[Job, ...]


@dataclass(frozen=True)
class Snapshot:
    invocation: Invocation
    local: LocalHandoff
    publication: Publication
    pr: PullRequest
    # Reader must supply the complete relevant workflow run/attempt set,
    # including pending and cancelled attempts, never just successful runs.
    runs_complete: bool
    runs: tuple[Run, ...]


@dataclass(frozen=True)
class Decision:
    outcome: Outcome
    reason: str
    run_id: int | None = None
    attempt: int | None = None
    tested_merge: str | None = None


class IEvidenceReader(Protocol):
    def read(self, request: HandoffRequest, *, timeout: float) -> Snapshot:
        """Read fresh authorization, invocation, publication, PR and CI evidence.

        Future adapters must enforce the supplied per-request timeout (at most
        15 seconds), translate provider data, verify provenance and report
        incomplete reads. The offline core cannot enforce network timeouts.
        No write, execution/global lock, or durable state is part of this port.
        """
        ...
