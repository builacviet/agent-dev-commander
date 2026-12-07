"""Layer: Infrastructure.
Responsibility: Private invocation journal, ordered lock scope and Codex process I/O.
Dependencies: application execution contracts, existing read adapters, standard library.
"""

import fcntl
import hashlib
import json
import os
import shutil
import subprocess
from contextlib import ExitStack, contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from commander.application.dispatch.evidence import ReadRefusal as Refusal
from commander.application.dispatch.execution import (
    ExecutionResources,
    ExecutionResult,
    PriorInvocation,
    ReceiptContextPins,
)
from commander.application.dispatch.preflight import VerifiedAssignment
from commander.application.dispatch.status import interpret
from commander.infrastructure.dispatch.invocation_reader import (
    FileInvocationReader,
    events,
    process_identity,
    read_json,
)


def now() -> str:
    return datetime.now(UTC).isoformat()


def git(path: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(path), *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    if result.returncode:
        raise Refusal("Git verification failed")
    return result.stdout.strip()


def _private_opener(path: str, flags: int) -> int:
    # Set creation permissions at open time, including for direct use-case callers.
    return os.open(path, flags, 0o600)


def _coder_environment() -> dict[str, str]:
    return {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("GITHUB_AUTOMATION_", "NOTION_AUTOMATION_"))
    }


def atomic(path: Path, value: object) -> None:
    temp = path.with_suffix(".tmp")
    with open(temp, "x", encoding="utf-8", opener=_private_opener) as stream:
        json.dump(value, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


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


def worktree_evidence(worktree: Path) -> dict:
    try:
        return {
            "head": git(worktree, "rev-parse", "HEAD"),
            "dirty": bool(
                git(worktree, "status", "--porcelain", "--untracked-files=all")
            ),
        }
    except Refusal:
        return {"head": None, "dirty": None}


def authority_record(assignment: VerifiedAssignment) -> dict:
    authority = asdict(assignment.binding)
    if assignment.session is not None:
        authority.update(
            session=assignment.session, prior_invocation=assignment.prior_invocation
        )
    return authority


class FileInvocationStore:
    def __init__(self, task_dir: Path, worktree: Path):
        self.task_dir, self.worktree = task_dir, worktree

    def history(self) -> tuple[str, ...]:
        self.runs = tuple(run.name for run in sorted(self.task_dir.glob("run-*")))
        return self.runs

    def previous(
        self, invocation: str, assignment: VerifiedAssignment
    ) -> PriorInvocation:
        previous = self.task_dir / invocation
        meta = read_json(previous / "invocation.json")
        ev, malformed = events(previous / "events.jsonl")
        outcome = (
            read_json(previous / "outcome.json")
            if (previous / "outcome.json").exists()
            else None
        )
        authority = authority_record(assignment)
        return PriorInvocation(
            invocation,
            malformed,
            bool(outcome),
            all(
                meta.get(k) == authority[k]
                for k in ("task", "repository", "base", "branch", "worktree")
            ),
            tuple(e["type"] for e in ev),
            tuple(
                e.get("thread_id") == assignment.session
                for e in ev
                if e["type"] == "thread.started"
            ),
        )

    def create(self, assignment: VerifiedAssignment, prompt: str, version: str) -> None:
        run = self.task_dir / f"run-{len(self.runs) + 1:06d}"
        self.run = run
        worktree = self.worktree
        authority = authority_record(assignment)
        run.mkdir(mode=0o700)
        with open(
            run / "prompt.txt", "x", encoding="utf-8", opener=_private_opener
        ) as prompt_log:
            prompt_log.write(prompt)
            prompt_log.flush()
            os.fsync(prompt_log.fileno())
        (run / "final.txt").touch(mode=0o600, exist_ok=False)
        atomic(
            run / "invocation.json",
            {
                **authority,
                "started_at": now(),
                "worktree_before": worktree_evidence(worktree),
                "invocation": run.name,
                "operator_uid": os.getuid(),
                "codex_path": shutil.which("codex"),
                "codex_version": version,
            },
        )

    def receipt_prompt(self, prompt: str, pins: ReceiptContextPins) -> str:
        # The immutable invocation metadata is written before Codex starts.
        atomic(
            self.run / "receipt-pins.json",
            {"page": pins.page, "revision": pins.revision},
        )
        effective = (
            prompt
            + "\n\nAutomation opt-in: after local verification and Draft publication, "
            + "obtain receipt context using python /opt/commander-monitor/scripts/codex_dispatch.py "
            + f"receipt-context --task {self.task_dir.name} --invocation {self.run.name}. "
            + "Use only that output and the actual PR number and current HEAD for "
            + "github-coder --receipt-v1. If context or checks are unavailable, "
            + "stop and follow the manual blocker path; never guess or declare false PASS. "
            + "After receipt publication exit without waiting for CI or routing Notion."
        )
        atomic(
            self.run / "effective-prompt.json",
            {
                "prompt": effective,
                "sha256": hashlib.sha256(effective.encode("utf-8")).hexdigest(),
            },
        )
        return effective

    def finish(self, rc: int) -> None:
        run, worktree = self.run, self.worktree
        atomic(
            run / "outcome.json",
            {
                "exit_code": rc,
                "ended_at": now(),
                "worktree_after": worktree_evidence(worktree),
            },
        )

    def result(self, task: str, exit_code: int) -> ExecutionResult:
        reader = FileInvocationReader(self.task_dir.parent)
        state = interpret(reader.read_run(self.run)[0]).state.value
        change = interpret(reader.read_run(self.run)[0]).change_evidence
        return ExecutionResult(task, state, change, str(self.run), exit_code)


class CodexProcessRunner:
    def __init__(self, store: FileInvocationStore, lock, registry_lock):
        self.store, self.lock, self.registry_lock = store, lock, registry_lock

    def version(self) -> tuple[int, str]:
        result = subprocess.run(
            ["codex", "--version"],
            env=_coder_environment(),
            umask=0o077,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
        return result.returncode, result.stdout.strip()

    def prompt(self, reference: str) -> str:
        return Path(reference).read_text(encoding="utf-8")

    def run(self, assignment: VerifiedAssignment, prompt: str) -> int:
        run, worktree = self.store.run, self.store.worktree
        lock, registry_lock = self.lock, self.registry_lock
        binding = assignment.binding
        argv = [
            "codex",
            "exec",
            "-m",
            binding.model,
            "-c",
            f"model_reasoning_effort={json.dumps(binding.effort)}",
            "-c",
            'sandbox_mode="workspace-write"',
            "-c",
            f"sandbox_workspace_write.network_access={binding.network}",
            "-c",
            'approval_policy="on-request"',
            "-c",
            'approvals_reviewer="auto_review"',
            "--json",
            "-o",
            str(run / "final.txt"),
        ]
        if assignment.session is not None:
            argv += ["resume", assignment.session]
        argv += [prompt]
        with (
            open(run / "events.jsonl", "xb", opener=_private_opener) as out,
            open(run / "stderr.log", "xb", opener=_private_opener) as err,
        ):
            process = subprocess.Popen(
                argv,
                cwd=worktree,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                shell=False,
                env=_coder_environment(),
                # Match the CLI child environment without changing the caller umask.
                umask=0o077,
                pass_fds=(lock.fileno(), registry_lock.fileno()),
            )
            atomic(
                run / "process.json",
                {"pid": process.pid, "starttime": process_identity(process.pid)},
            )
            rc = process.wait()
            out.flush()
            err.flush()
            os.fsync(out.fileno())
            os.fsync(err.fileno())
        return rc


class FileExecutionScope:
    @contextmanager
    def acquire(self, assignment: VerifiedAssignment):
        worktree = Path(assignment.binding.worktree)
        task = assignment.binding.task
        root = state_root(worktree)
        task_dir = root / task
        task_dir.mkdir(mode=0o700, exist_ok=True)
        if (
            task_dir.is_symlink()
            or task_dir.stat().st_uid != os.getuid()
            or task_dir.stat().st_mode & 0o077
        ):
            raise Refusal("Unsafe task directory")
        with ExitStack() as stack:
            registry_lock = stack.enter_context(
                open(root / "registry.lock", "a+", opener=_private_opener)
            )
            try:
                fcntl.flock(registry_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Refusal("Another task invocation is active") from exc
            for other in root.iterdir():
                if not other.is_dir() or other == task_dir:
                    continue
                for old in other.glob("run-*"):
                    if old.is_symlink() or not old.is_dir():
                        raise Refusal("Invalid registry evidence")
                    if read_json(old / "invocation.json").get("worktree") == str(
                        worktree
                    ):
                        raise Refusal("Worktree belongs to another task")
            lock = stack.enter_context(
                open(task_dir / "lock", "a+", opener=_private_opener)
            )
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Refusal("Task already has an active invocation") from exc
            store = FileInvocationStore(task_dir, worktree)
            yield ExecutionResources(
                store, CodexProcessRunner(store, lock, registry_lock)
            )
