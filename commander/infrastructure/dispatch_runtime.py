"""Concrete Git and Codex process operations."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from commander.application.dispatch_contracts import (
    DispatchRequest,
    Refusal,
    WorktreeRegistration,
)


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


def process_identity(pid: int) -> str | None:
    try:
        # comm may contain spaces and parentheses; fields following its final ')' start at state.
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        if fields[0] == "Z":
            return None
        return fields[19]  # starttime, field 22
    except (OSError, IndexError):
        return None


class DispatchRuntime:
    process_identity = staticmethod(process_identity)

    def checkout_root(self, worktree: Path) -> str:
        return git(worktree, "rev-parse", "--show-toplevel")

    def checkout_branch(self, worktree: Path) -> str:
        return git(worktree, "branch", "--show-current")

    def matches_repository(self, worktree: Path, repository: str) -> bool:
        # Preserve exactly the previously accepted provider URL spellings.
        remote = git(worktree, "remote", "get-url", "origin")
        return remote in (
            f"https://github.com/{repository}.git",
            f"https://github.com/{repository}",
            f"git@github.com:{repository}.git",
        )

    def registration(self, worktree: Path, branch: str) -> WorktreeRegistration:
        listing = git(worktree, "worktree", "list", "--porcelain").split("\n\n")
        registered = any(
            f"worktree {worktree}\n" in block + "\n"
            and f"branch refs/heads/{branch}" in block
            for block in listing
        )
        dedicated = (
            registered
            and len(listing) >= 2
            and listing[0].splitlines()[0] != f"worktree {worktree}"
        )
        return WorktreeRegistration(registered, dedicated)

    def has_changes(self, worktree: Path, *, all_untracked: bool = False) -> bool:
        flags = ("--untracked-files=all",) if all_untracked else ()
        return bool(git(worktree, "status", "--porcelain", *flags))

    def head(self, worktree: Path) -> str:
        return git(worktree, "rev-parse", "HEAD")

    def verify_ancestry(self, worktree: Path, base: str) -> None:
        git(worktree, "merge-base", "--is-ancestor", base, "HEAD")

    def version(self) -> str:
        version = subprocess.run(
            ["codex", "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
        if version.returncode:
            raise Refusal("Codex CLI version unavailable or mismatched")
        return version.stdout.strip()

    def now(self) -> str:
        return datetime.now(UTC).isoformat()

    def operator_uid(self) -> int:
        return os.getuid()

    def codex_path(self) -> str | None:
        return shutil.which("codex")


class InvocationLauncher:
    """A process inherits precisely the locks held by this invocation scope."""

    def __init__(self, handles: tuple[int, int]):
        self.handles = handles

    @contextmanager
    def launch(
        self, request: DispatchRequest, prompt: str, run: Path, worktree: Path
    ) -> Iterator[subprocess.Popen]:
        argv = [
            "codex",
            "exec",
            "-m",
            request.model,
            "-c",
            f"model_reasoning_effort={json.dumps(request.effort)}",
            "-c",
            'sandbox_mode="workspace-write"',
            "-c",
            f"sandbox_workspace_write.network_access={request.network}",
            "-c",
            'approval_policy="on-request"',
            "-c",
            'approvals_reviewer="auto_review"',
            "--json",
            "-o",
            str(run / "final.txt"),
        ]
        if request.command == "resume":
            argv += ["resume", request.session]
        argv += [prompt]
        with (
            (run / "events.jsonl").open("xb") as out,
            (run / "stderr.log").open("xb") as err,
        ):
            process = subprocess.Popen(
                argv,
                cwd=worktree,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                shell=False,
                pass_fds=self.handles,
            )
            yield process
            out.flush()
            err.flush()
            os.fsync(out.fileno())
            os.fsync(err.fileno())
