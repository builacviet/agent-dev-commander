"""Dispatcher requests and I/O ports; paths are values, never opened here."""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


class Refusal(Exception):
    """An invocation cannot safely proceed."""


@dataclass(frozen=True)
class DispatchRequest:
    command: str
    task: str
    repository: str = ""
    base: str = ""
    branch: str = ""
    worktree: str = ""
    model: str = ""
    effort: str = ""
    prompt: str = ""
    authorization: str = ""
    network: str = ""
    session: str = ""


@dataclass(frozen=True)
class DispatchResult:
    payload: dict
    exit_code: int


@dataclass(frozen=True)
class InvocationEvidence:
    metadata: dict
    events: list[dict]
    malformed: bool
    outcome: dict | None
    live: bool


class IRunningProcess(Protocol):
    pid: int

    def wait(self) -> int: ...


class IInvocationLauncher(Protocol):
    def launch(
        self, request: DispatchRequest, prompt: str, run: Path, worktree: Path
    ) -> AbstractContextManager[IRunningProcess]: ...


class IRegistryLease(Protocol):
    def task_lock(
        self, task_dir: Path
    ) -> AbstractContextManager[IInvocationLauncher]: ...


class IDispatchRuntime(Protocol):
    def git(self, path: Path, *args: str) -> str: ...
    def version(self) -> str: ...
    def now(self) -> str: ...
    def operator_uid(self) -> int: ...
    def codex_path(self) -> str | None: ...
    def process_identity(self, pid: int) -> str | None: ...


class IDispatchState(Protocol):
    def resolve_worktree(self, value: str) -> Path: ...
    def read_json(self, path: Path) -> dict: ...
    def read_bytes(self, path: Path) -> bytes: ...
    def read_prompt(self, path: Path) -> str: ...
    def state_root(self, worktree: Path) -> Path: ...
    def status_directory(self, task: str) -> Path: ...
    def prepare_task(self, root: Path, task: str) -> Path: ...
    def registry_lock(self, root: Path) -> AbstractContextManager[IRegistryLease]: ...
    def other_invocations(self, root: Path, task_dir: Path) -> list[Path]: ...
    def runs(self, task_dir: Path, *, directories_only: bool = False) -> list[Path]: ...
    def events(self, path: Path) -> tuple[list[dict], bool]: ...
    def outcome(self, run: Path) -> dict | None: ...
    def evidence(self, run: Path) -> InvocationEvidence: ...
    def prepare_run(self, run: Path, prompt: str) -> None: ...
    def atomic(self, path: Path, value: object) -> None: ...


class IPrivateStateReader(Protocol):
    def private_dir(self, path: Path) -> bool: ...
    def read_private(
        self, path: Path, limit: int, *, tail: bool = False
    ) -> tuple[bytes, bool]: ...
    def record(self, path: Path) -> dict: ...
