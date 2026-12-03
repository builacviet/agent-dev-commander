"""Private registry persistence, locking and bounded monitor reads."""

from __future__ import annotations

import fcntl
import json
import os
import stat
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from commander.application.dispatch_contracts import InvocationEvidence, Refusal
from commander.infrastructure.dispatch_runtime import (
    InvocationLauncher,
    git,
    process_identity,
)


def atomic(path: Path, value: object) -> None:
    temp = path.with_suffix(".tmp")
    with temp.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Refusal("Missing or invalid record") from exc
    if not isinstance(value, dict):
        raise Refusal("Invalid record")
    return value


def state_root(worktree: Path) -> Path:
    # A single fixed per-user registry prevents different log paths creating duplicates.
    root = Path.home() / ".local" / "state" / "commander-dispatch"
    if root.resolve() != root.absolute():
        raise Refusal("State directory must not traverse symlinks")
    # Check before creating anything, including when a parent is a Git root.
    existing = root
    while not existing.exists():
        existing = existing.parent
    probe = subprocess.run(
        ["git", "-C", str(existing), "rev-parse", "--git-dir"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if probe.returncode == 0:
        raise Refusal("State directory is inside a Git repository")
    for line in git(worktree, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            other = Path(line[9:]).resolve()
            if root == other or other in root.parents or root in other.parents:
                raise Refusal("State directory overlaps a worktree")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise Refusal("State directory must be private and owned by the operator")
    return root


def events(path: Path) -> tuple[list[dict], bool]:
    result = []
    malformed = False
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return [], True
    for line in data.splitlines():
        try:
            item = json.loads(line)
            if not isinstance(item, dict) or not isinstance(item.get("type"), str):
                raise TypeError
            result.append(item)
        except (ValueError, TypeError, UnicodeDecodeError):
            malformed = True
    if data and not data.endswith(b"\n"):
        malformed = True
    return result, malformed


class DispatchState:
    read_json = staticmethod(read_json)
    state_root = staticmethod(state_root)
    events = staticmethod(events)
    atomic = staticmethod(atomic)

    def resolve_worktree(self, value: str) -> Path:
        return Path(value).resolve(strict=True)

    def read_bytes(self, path: Path) -> bytes:
        return path.read_bytes()

    def read_prompt(self, path: Path) -> str:
        return path.read_text(encoding="utf-8")

    def status_directory(self, task: str) -> Path:
        root = Path.home() / ".local" / "state" / "commander-dispatch"
        task_dir = root / task
        if root.resolve() != root.absolute() or not task_dir.is_dir():
            raise Refusal("Task state unavailable")
        return task_dir

    def prepare_task(self, root: Path, task: str) -> Path:
        task_dir = root / task
        task_dir.mkdir(mode=0o700, exist_ok=True)
        if (
            task_dir.is_symlink()
            or task_dir.stat().st_uid != os.getuid()
            or task_dir.stat().st_mode & 0o077
        ):
            raise Refusal("Unsafe task directory")
        return task_dir

    @contextmanager
    def registry_lock(self, root: Path) -> Iterator[RegistryLease]:
        with (root / "registry.lock").open("a+") as registry_lock:
            try:
                fcntl.flock(registry_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Refusal("Another task invocation is active") from exc
            yield RegistryLease(registry_lock.fileno())

    def other_invocations(self, root: Path, task_dir: Path) -> list[Path]:
        result = []
        for other in root.iterdir():
            if not other.is_dir() or other == task_dir:
                continue
            for old in other.glob("run-*"):
                if old.is_symlink() or not old.is_dir():
                    raise Refusal("Invalid registry evidence")
                result.append(old)
        return result

    def runs(self, task_dir: Path, *, directories_only: bool = False) -> list[Path]:
        return [
            p
            for p in sorted(task_dir.glob("run-*"))
            if not directories_only or p.is_dir()
        ]

    def outcome(self, run: Path) -> dict | None:
        return (
            read_json(run / "outcome.json") if (run / "outcome.json").exists() else None
        )

    def evidence(self, run: Path) -> InvocationEvidence:
        meta = read_json(run / "invocation.json")
        ev, malformed = events(run / "events.jsonl")
        outcome = self.outcome(run)
        live = False
        with (run.parent / "lock").open("a+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(lock, fcntl.LOCK_UN)
            except BlockingIOError:
                live = True
        process = (
            read_json(run / "process.json") if (run / "process.json").exists() else {}
        )
        pid = process.get("pid")
        live = (
            live
            and type(pid) is int
            and process.get("starttime") is not None
            and process_identity(pid) == process["starttime"]
        )
        return InvocationEvidence(meta, ev, malformed, outcome, live)

    def prepare_run(self, run: Path, prompt: str) -> None:
        run.mkdir(mode=0o700)
        with (run / "prompt.txt").open("x", encoding="utf-8") as prompt_log:
            prompt_log.write(prompt)
            prompt_log.flush()
            os.fsync(prompt_log.fileno())
        (run / "final.txt").touch(mode=0o600, exist_ok=False)


class RegistryLease:
    """Keep the registry lease while checking ownership, then acquire the task lock."""

    def __init__(self, registry_handle: int):
        self.registry_handle = registry_handle

    @contextmanager
    def task_lock(self, task_dir: Path) -> Iterator[InvocationLauncher]:
        with (task_dir / "lock").open("a+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Refusal("Task already has an active invocation") from exc
            yield InvocationLauncher((lock.fileno(), self.registry_handle))


class PrivateStateReader:
    def private_dir(self, path: Path) -> bool:
        try:
            info = path.lstat()
            return (
                path.absolute() == path.resolve()
                and stat.S_ISDIR(info.st_mode)
                and info.st_uid == os.getuid()
                and not info.st_mode & 0o077
            )
        except (OSError, RuntimeError):
            return False

    def read_private(
        self, path: Path, limit: int, *, tail: bool = False
    ) -> tuple[bytes, bool]:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_mode & 0o077
                or info.st_nlink != 1
            ):
                raise ValueError("unsafe record")
            truncated = info.st_size > limit
            if truncated and not tail:
                raise ValueError("record too large")
            if truncated:
                stream.seek(info.st_size - limit)
            data = stream.read(limit + 1)
            if len(data) > limit:
                if not tail:
                    raise ValueError("record too large")
                data = data[:limit]
                truncated = True
            if tail and info.st_size > limit:
                data = data.partition(b"\n")[2]
            return data, truncated

    def record(self, path: Path) -> dict:
        data, _ = self.read_private(path, 32 * 1024)
        value = json.loads(data)
        if not isinstance(value, dict):
            raise TypeError("invalid record")
        return value
