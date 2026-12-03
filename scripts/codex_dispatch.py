"""Operator-driven Codex dispatch; authorization must be verified independently."""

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


class Refusal(Exception):
    pass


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


def process_identity(pid: int) -> str | None:
    try:
        # comm may contain spaces and parentheses; fields following its final ')' start at state.
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        if fields[0] == "Z":
            return None
        return fields[19]  # starttime, field 22
    except (OSError, IndexError):
        return None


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


def change_evidence(before: object, after: object) -> str:
    if not isinstance(before, dict) or not isinstance(after, dict):
        return "unknown"
    if (
        not before.get("head")
        or not after.get("head")
        or type(before.get("dirty")) is not bool
        or type(after.get("dirty")) is not bool
    ):
        return "unknown"
    if before["head"] != after["head"] or before["dirty"] != after["dirty"]:
        return "changed"
    return "unknown" if before["dirty"] else "unchanged"


def inspect(run: Path) -> dict:
    meta = read_json(run / "invocation.json")
    ev, malformed = events(run / "events.jsonl")
    threads = [e.get("thread_id") for e in ev if e["type"] == "thread.started"]
    valid_thread = (
        len(threads) == 1
        and isinstance(threads[0], str)
        and bool(
            re.fullmatch(
                r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
                threads[0],
            )
        )
    )
    if meta.get("session") and threads != [meta["session"]]:
        valid_thread = False
    starts = sum(e["type"] == "turn.started" for e in ev)
    types = [e["type"] for e in ev]
    ordered = (
        valid_thread
        and starts == 1
        and types.index("thread.started") < types.index("turn.started")
    )
    ends = [e["type"] for e in ev if e["type"] in ("turn.completed", "turn.failed")]
    progress = ordered and any(
        kind in ("item.started", "item.updated", "item.completed")
        for kind in types[types.index("turn.started") + 1 :]
    )
    outcome = (
        read_json(run / "outcome.json") if (run / "outcome.json").exists() else None
    )
    # The lock is inherited by the launched process. Status never treats a PID alone as liveness.
    live = False
    with (run.parent / "lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(lock, fcntl.LOCK_UN)
        except BlockingIOError:
            live = True
    process = read_json(run / "process.json") if (run / "process.json").exists() else {}
    pid = process.get("pid")
    live = (
        live
        and type(pid) is int
        and process.get("starttime") is not None
        and process_identity(pid) == process["starttime"]
    )
    if live and ordered and progress and not ends and not malformed:
        state = "RUNNING"
    elif live:
        state = "STARTING_OR_AMBIGUOUS"
    elif (
        outcome
        and ordered
        and len(ends) == 1
        and not malformed
        and types.index(ends[0]) > types.index("turn.started")
    ):
        state = "STOPPED_RECONCILE"
    else:
        state = "AMBIGUOUS_RECONCILE"
    return {
        "state": state,
        "session": threads[0] if valid_thread else None,
        "events": ev,
        "malformed": malformed,
        "outcome": outcome,
        "metadata": meta,
        "change_evidence": change_evidence(
            meta.get("worktree_before"),
            outcome.get("worktree_after") if outcome else None,
        ),
    }


def telemetry(runs: list[tuple[Path, dict]]) -> dict:
    keys = (
        "input_tokens",
        "cached_input_tokens",
        "cache_write_input_tokens",
        "output_tokens",
        "reasoning_output_tokens",
    )
    turns, seen = [], set()
    incomplete_invocations = []
    ambiguous_duplicates = False
    for run, result in runs:
        if result["malformed"] or not any(
            e["type"] in ("turn.completed", "turn.failed") for e in result["events"]
        ):
            incomplete_invocations.append(run.name)
        for event in result["events"]:
            if event["type"] not in ("turn.completed", "turn.failed"):
                continue
            fingerprint = json.dumps(event, sort_keys=True, separators=(",", ":"))
            if fingerprint in seen:
                ambiguous_duplicates = True
                continue
            seen.add(fingerprint)
            usage = event.get("usage")
            valid = isinstance(usage, dict)
            values = {}
            for key in keys:
                value = usage.get(key) if valid else None
                values[key] = value if type(value) is int and value >= 0 else None
            if (
                values["input_tokens"] is not None
                and values["cached_input_tokens"] is not None
                and values["cached_input_tokens"] > values["input_tokens"]
            ):
                values["cached_input_tokens"] = None
            if (
                values["output_tokens"] is not None
                and values["reasoning_output_tokens"] is not None
                and values["reasoning_output_tokens"] > values["output_tokens"]
            ):
                values["reasoning_output_tokens"] = None
            if (
                values["input_tokens"] is not None
                and values["cached_input_tokens"] is not None
                and values["cached_input_tokens"] <= values["input_tokens"]
            ):
                values["uncached_input_tokens"] = (
                    values["input_tokens"] - values["cached_input_tokens"]
                )
            else:
                values["uncached_input_tokens"] = None
            inp, cached = values["input_tokens"], values["cached_input_tokens"]
            values["cache_hit_percent"] = (
                cached * 100 / inp
                if inp and cached is not None and cached <= inp
                else None
            )
            unknown = set(usage) - set(keys) if valid else set()
            turns.append(
                {
                    "invocation": run.name,
                    "model": result["metadata"]["model"],
                    "effort": result["metadata"]["effort"],
                    "outcome": event["type"],
                    "usage": values,
                    "unknown_fields_present": bool(unknown),
                }
            )
    totals = {}
    for key in (*keys, "uncached_input_tokens"):
        values = [t["usage"][key] for t in turns]
        totals[key] = (
            sum(v for v in values if v is not None)
            if values and all(v is not None for v in values)
            else None
        )
    if ambiguous_duplicates or incomplete_invocations:
        totals = {key: None for key in totals}
    inp, cached = totals["input_tokens"], totals["cached_input_tokens"]
    totals["cache_hit_percent"] = (
        cached * 100 / inp if inp and cached is not None and cached <= inp else None
    )
    return {
        "turns": turns,
        "total": totals,
        "incomplete_invocations": incomplete_invocations,
        "ambiguous_duplicate_records": ambiguous_duplicates,
        "deduplication": "Identical records may be replays or distinct turns; aggregate is unknown when ambiguous",
    }


def coder_environment() -> dict[str, str]:
    """Keep Automation configuration out of the child; mounts remain readable."""
    return {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("GITHUB_AUTOMATION_", "NOTION_AUTOMATION_"))
    }


def post_exit_handoff(authority: dict | None, run: Path) -> str:
    if authority is None:
        return "DISABLED"
    try:
        if __package__:
            from .ci_handoff_api import run_authorized
        else:
            from ci_handoff_api import run_authorized
        return run_authorized(authority, run)
    except (
        RuntimeError,
        Refusal,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        ImportError,
    ):
        # A handoff failure never changes the existing Codex return semantics.
        # Preserve its journal and require explicit reconciliation; no retries.
        return "RECONCILE_REQUIRED"


def main() -> int:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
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
            p.add_argument("--ci-handoff-authorization")
            p.add_argument("--network", required=True, choices=("true", "false"))
        if name == "resume":
            p.add_argument("--session", required=True)
    args = parser.parse_args()
    try:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}", args.task):
            raise Refusal("Invalid task ID")
        # Status uses the same fixed registry; validation of its safety occurred on creation.
        if args.command == "status":
            root = Path.home() / ".local" / "state" / "commander-dispatch"
            task_dir = root / args.task
            if root.resolve() != root.absolute() or not task_dir.is_dir():
                raise Refusal("Task state unavailable")
            runs = [
                (p, inspect(p)) for p in sorted(task_dir.glob("run-*")) if p.is_dir()
            ]
            if not runs:
                raise Refusal("No invocation evidence")
            latest = runs[-1][1]
            print(
                json.dumps(
                    {
                        "task": args.task,
                        "state": latest["state"],
                        "session": latest["session"],
                        "change_evidence": latest["change_evidence"],
                        "exit_code": latest["outcome"].get("exit_code")
                        if latest["outcome"]
                        else None,
                        "log_directory": str(task_dir),
                        "usage": telemetry(runs),
                        "note": "Task completion, publication and CI require independent evidence.",
                    }
                )
            )
            return 0
        handoff_authority = (
            read_json(Path(args.ci_handoff_authorization))
            if args.ci_handoff_authorization
            else None
        )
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
                env=coder_environment(),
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
                    env=coder_environment(),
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
        handoff_status = post_exit_handoff(handoff_authority, run)
        print(
            json.dumps(
                {
                    "ci_handoff": handoff_status,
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
