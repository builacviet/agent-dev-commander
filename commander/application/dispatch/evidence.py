"""Layer: Application.
Responsibility: Typed invocation and usage evidence.
Dependencies: standard library only.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class ReadRefusal(Exception):
    pass


class InvocationState(StrEnum):
    RUNNING = "RUNNING"
    STARTING = "STARTING_OR_AMBIGUOUS"
    STOPPED = "STOPPED_RECONCILE"
    AMBIGUOUS = "AMBIGUOUS_RECONCILE"


@dataclass(frozen=True)
class WorktreeComparison:
    heads_present: bool
    heads_match: bool
    before_dirty: bool | None
    after_dirty: bool | None


@dataclass(frozen=True)
class UsageValues:
    input_tokens: int | None = None
    cached_input_tokens: int | None = None
    cache_write_input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_output_tokens: int | None = None
    uncached_input_tokens: int | None = None
    cache_hit_percent: float | None = None


@dataclass(frozen=True)
class EventEvidence:
    kind: str
    thread: str | None
    fingerprint: str | None
    usage: UsageValues
    unknown_usage_fields: bool


@dataclass(frozen=True)
class InvocationEvidence:
    invocation: str
    model: str | None
    effort: str | None
    expected_session: str | None
    events: tuple[EventEvidence, ...]
    malformed: bool
    live: bool = False
    has_outcome: bool = False
    exit_code: int | None = None
    worktree: WorktreeComparison | None = None
    invalid_expected_session: bool = False


@dataclass(frozen=True)
class TaskEvidence:
    log_directory: str
    invocations: tuple[InvocationEvidence, ...]


class IInvocationReader(Protocol):
    def read_task(self, task: str) -> TaskEvidence: ...
