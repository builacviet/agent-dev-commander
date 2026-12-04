"""Layer: Interfaces (legacy start/resume lifecycle).
Responsibility: Operator-driven Codex dispatch; authorization is verified independently.
Dependencies: status application/composition, read adapter compatibility, standard library.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path

# Support the existing direct script path in both source and installed layouts.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from commander.application.dispatch.evidence import ReadRefusal as Refusal
from commander.application.dispatch.status import interpret
from commander.application.dispatch.telemetry import summarize_usage
from commander.composition.dispatch_deps import status_dependencies
from commander.infrastructure.dispatch.invocation_reader import (
    FileInvocationReader,
    events,
    invocation_evidence,
    process_identity,
)
from commander.interfaces.cli.dispatch import status_response, usage_response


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


def validate(args: argparse.Namespace) -> tuple[Path, dict]:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}", args.task):
        raise Refusal("Invalid task ID")
    if not re.fullmatch(r"[0-9a-f]{40}", args.base):
        raise Refusal("Invalid base")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repository):
        raise Refusal("Invalid repository")
    if not args.branch.startswith("codex/") or not re.fullmatch(
        r"codex/[A-Za-z0-9._/-]+", args.branch
    ):
        raise Refusal("Invalid task branch")
    worktree = Path(args.worktree).resolve(strict=True)
    if git(worktree, "rev-parse", "--show-toplevel") != str(worktree):
        raise Refusal("Worktree mismatch")
    if git(worktree, "branch", "--show-current") != args.branch:
        raise Refusal("Branch mismatch")
    remote = git(worktree, "remote", "get-url", "origin")
    if remote not in (
        f"https://github.com/{args.repository}.git",
        f"https://github.com/{args.repository}",
        f"git@github.com:{args.repository}.git",
    ):
        raise Refusal("Repository mismatch")
    listing = git(worktree, "worktree", "list", "--porcelain").split("\n\n")
    if not any(
        f"worktree {worktree}\n" in block + "\n"
        and f"branch refs/heads/{args.branch}" in block
        for block in listing
    ):
        raise Refusal("Dedicated worktree not registered")
    if len(listing) < 2 or listing[0].splitlines()[0] == f"worktree {worktree}":
        raise Refusal("Dedicated worktree required")
    if args.command == "start" and git(worktree, "status", "--porcelain"):
        raise Refusal("Start requires a clean worktree")
    if args.command == "start" and git(worktree, "rev-parse", "HEAD") != args.base:
        raise Refusal("Start requires exact base HEAD")
    git(worktree, "merge-base", "--is-ancestor", args.base, "HEAD")
    record = read_json(Path(args.authorization))
    expected = {
        "task": args.task,
        "repository": args.repository,
        "base": args.base,
        "branch": args.branch,
        "worktree": str(worktree),
        "model": args.model,
        "effort": args.effort,
        "network": args.network,
        "reviewer": "auto_review",
        "operation": args.command,
        "prompt_sha256": hashlib.sha256(Path(args.prompt).read_bytes()).hexdigest(),
    }
    if args.command == "resume":
        if not re.fullmatch(
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
            args.session,
        ):
            raise Refusal("Invalid session ID")
        expected["session"] = args.session
        previous = record.get("prior_invocation")
        if not isinstance(previous, str) or not re.fullmatch(r"run-[0-9]{6}", previous):
            raise Refusal("Resume authorization must identify the prior invocation")
        expected["prior_invocation"] = previous
    if (
        any(record.get(k) != v for k, v in expected.items())
        or record.get("approved") is not True
    ):
        raise Refusal("Authorization record does not match invocation")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}", args.model):
        raise Refusal("Invalid model")
    if args.effort not in (
        "none",
        "minimal",
        "low",
        "medium",
        "high",
        "xhigh",
        "max",
        "ultra",
    ):
        raise Refusal("Invalid effort")
    return worktree, expected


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


def inspect(run: Path) -> dict:
    evidence, raw = FileInvocationReader(run.parent.parent).read_run(run)
    result = interpret(evidence)
    return {
        **raw,
        "state": result.state.value,
        "session": result.session,
        "change_evidence": result.change_evidence,
    }


def telemetry(runs: list[tuple[Path, dict]]) -> dict:
    return usage_response(
        summarize_usage(
            tuple(invocation_evidence(run.name, result) for run, result in runs)
        ),
        {run.name: result for run, result in runs},
    )


def main() -> int:
    os.umask(0o077)
    parser = argparse.ArgumentParser(
        description="Operator-driven Codex dispatch; authorization must be verified independently."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("start", "resume", "status"):
        p = sub.add_parser(name)
        p.add_argument("--task", required=True)
        if name != "status":
            for flag in (
                "repository",
                "base",
                "branch",
                "worktree",
                "model",
                "effort",
                "prompt",
                "authorization",
            ):
                p.add_argument("--" + flag, required=True)
            p.add_argument("--network", required=True, choices=("true", "false"))
        if name == "resume":
            p.add_argument("--session", required=True)
    args = parser.parse_args()
    try:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}", args.task):
            raise Refusal("Invalid task ID")
        # Status uses the same fixed registry; validation of its safety occurred on creation.
        if args.command == "status":
            use_case, legacy_records = status_dependencies()
            print(json.dumps(status_response(args.task, use_case, legacy_records)))
            return 0
        worktree, authority = validate(args)
        root = state_root(worktree)
        task_dir = root / args.task
        task_dir.mkdir(mode=0o700, exist_ok=True)
        if (
            task_dir.is_symlink()
            or task_dir.stat().st_uid != os.getuid()
            or task_dir.stat().st_mode & 0o077
        ):
            raise Refusal("Unsafe task directory")
        with ExitStack() as stack:
            registry_lock = stack.enter_context((root / "registry.lock").open("a+"))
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
            lock = stack.enter_context((task_dir / "lock").open("a+"))
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Refusal("Task already has an active invocation") from exc
            runs = sorted(task_dir.glob("run-*"))
            if args.command == "start" and runs:
                raise Refusal("Task already has invocation evidence")
            if args.command == "resume":
                if not runs:
                    raise Refusal("No existing session")
                if authority["prior_invocation"] != runs[-1].name:
                    raise Refusal("Resume authorization is stale or already consumed")
                # Already holding the lock; inspect's liveness probe must not be used here.
                for previous in runs:
                    meta = read_json(previous / "invocation.json")
                    ev, malformed = events(previous / "events.jsonl")
                    outcome = (
                        read_json(previous / "outcome.json")
                        if (previous / "outcome.json").exists()
                        else None
                    )
                    threads = [
                        e.get("thread_id") for e in ev if e["type"] == "thread.started"
                    ]
                    ends = [
                        e for e in ev if e["type"] in ("turn.completed", "turn.failed")
                    ]
                    if (
                        malformed
                        or not outcome
                        or threads != [args.session]
                        or len(ends) != 1
                        or sum(e["type"] == "turn.started" for e in ev) != 1
                        or [e["type"] for e in ev].index("thread.started")
                        > [e["type"] for e in ev].index("turn.started")
                        or [e["type"] for e in ev].index(ends[0]["type"])
                        < [e["type"] for e in ev].index("turn.started")
                        or any(
                            meta.get(k) != authority[k]
                            for k in (
                                "task",
                                "repository",
                                "base",
                                "branch",
                                "worktree",
                            )
                        )
                    ):
                        raise Refusal("Prior invocation requires manual reconciliation")
            version = subprocess.run(
                ["codex", "--version"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
            )
            if version.returncode or version.stdout.strip() != "codex-cli 0.161.0":
                raise Refusal("Codex CLI version unavailable or mismatched")
            prompt = Path(args.prompt).read_text(encoding="utf-8")
            if (
                not prompt.strip()
                or prompt.startswith("-")
                or "\x00" in prompt
                or hashlib.sha256(prompt.encode()).hexdigest()
                != authority["prompt_sha256"]
            ):
                raise Refusal("Invalid prompt")
            run = task_dir / f"run-{len(runs) + 1:06d}"
            run.mkdir(mode=0o700)
            with (run / "prompt.txt").open("x", encoding="utf-8") as prompt_log:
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
                    "codex_version": version.stdout.strip(),
                },
            )
            argv = [
                "codex",
                "exec",
                "-m",
                args.model,
                "-c",
                f"model_reasoning_effort={json.dumps(args.effort)}",
                "-c",
                'sandbox_mode="workspace-write"',
                "-c",
                f"sandbox_workspace_write.network_access={args.network}",
                "-c",
                'approval_policy="on-request"',
                "-c",
                'approvals_reviewer="auto_review"',
                "--json",
                "-o",
                str(run / "final.txt"),
            ]
            if args.command == "resume":
                argv += ["resume", args.session]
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
            atomic(
                run / "outcome.json",
                {
                    "exit_code": rc,
                    "ended_at": now(),
                    "worktree_after": worktree_evidence(worktree),
                },
            )
        print(
            json.dumps(
                {
                    "task": args.task,
                    "state": inspect(run)["state"],
                    "change_evidence": inspect(run)["change_evidence"],
                    "log_directory": str(run),
                    "exit_code": rc,
                    "note": "Exit is not proof of task completion; inspect status and reconcile independently.",
                }
            )
        )
        return 0 if rc == 0 else 1
    except (Refusal, OSError, ValueError) as exc:
        print(
            f"dispatch refused: {exc if isinstance(exc, Refusal) else 'local operation failed'}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
