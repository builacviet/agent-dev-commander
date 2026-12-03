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

from commander.application.dispatch_contracts import DispatchRequest, Refusal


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
    git = staticmethod(git)
    process_identity = staticmethod(process_identity)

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
