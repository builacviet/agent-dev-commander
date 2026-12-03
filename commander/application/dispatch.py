"""Dispatch authorization and start/resume/status lifecycle use cases."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from commander.application.dispatch_contracts import (
    DispatchRequest,
    DispatchResult,
    IDispatchRuntime,
    IDispatchState,
    Refusal,
)
from commander.application.state import StateQueries
from commander.application.telemetry import telemetry


class DispatchUseCase:
    def __init__(
        self, state: IDispatchState, runtime: IDispatchRuntime, queries: StateQueries
    ):
        self.state = state
        self.runtime = runtime
        self.queries = queries

    def validate(self, args: DispatchRequest) -> tuple[Path, dict]:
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
        worktree = self.state.resolve_worktree(args.worktree)
        if self.runtime.git(worktree, "rev-parse", "--show-toplevel") != str(worktree):
            raise Refusal("Worktree mismatch")
        if self.runtime.git(worktree, "branch", "--show-current") != args.branch:
            raise Refusal("Branch mismatch")
        remote = self.runtime.git(worktree, "remote", "get-url", "origin")
        if remote not in (
            f"https://github.com/{args.repository}.git",
            f"https://github.com/{args.repository}",
            f"git@github.com:{args.repository}.git",
        ):
            raise Refusal("Repository mismatch")
        listing = self.runtime.git(worktree, "worktree", "list", "--porcelain").split(
            "\n\n"
        )
        if not any(
            f"worktree {worktree}\n" in block + "\n"
            and f"branch refs/heads/{args.branch}" in block
            for block in listing
        ):
            raise Refusal("Dedicated worktree not registered")
        if len(listing) < 2 or listing[0].splitlines()[0] == f"worktree {worktree}":
            raise Refusal("Dedicated worktree required")
        if args.command == "start" and self.runtime.git(
            worktree, "status", "--porcelain"
        ):
            raise Refusal("Start requires a clean worktree")
        if (
            args.command == "start"
            and self.runtime.git(worktree, "rev-parse", "HEAD") != args.base
        ):
            raise Refusal("Start requires exact base HEAD")
        self.runtime.git(worktree, "merge-base", "--is-ancestor", args.base, "HEAD")
        record = self.state.read_json(Path(args.authorization))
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
            "prompt_sha256": hashlib.sha256(
                self.state.read_bytes(Path(args.prompt))
            ).hexdigest(),
        }
        if args.command == "resume":
            if not re.fullmatch(
                r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
                args.session,
            ):
                raise Refusal("Invalid session ID")
            expected["session"] = args.session
            previous = record.get("prior_invocation")
            if not isinstance(previous, str) or not re.fullmatch(
                r"run-[0-9]{6}", previous
            ):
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

    def worktree_evidence(self, worktree: Path) -> dict:
        try:
            return {
                "head": self.runtime.git(worktree, "rev-parse", "HEAD"),
                "dirty": bool(
                    self.runtime.git(
                        worktree, "status", "--porcelain", "--untracked-files=all"
                    )
                ),
            }
        except Refusal:
            return {"head": None, "dirty": None}

    def execute(self, args: DispatchRequest) -> DispatchResult:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}", args.task):
            raise Refusal("Invalid task ID")
        if args.command == "status":
            task_dir = self.state.status_directory(args.task)
            runs = [
                (p, self.queries.inspect(p))
                for p in self.state.runs(task_dir, directories_only=True)
            ]
            if not runs:
                raise Refusal("No invocation evidence")
            latest = runs[-1][1]
            return DispatchResult(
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
                },
                0,
            )
        worktree, authority = self.validate(args)
        root = self.state.state_root(worktree)
        task_dir = self.state.prepare_task(root, args.task)
        with self.state.registry_lock(root) as registry:
            for old in self.state.other_invocations(root, task_dir):
                if self.state.read_json(old / "invocation.json").get("worktree") == str(
                    worktree
                ):
                    raise Refusal("Worktree belongs to another task")
            with registry.task_lock(task_dir) as launcher:
                runs = self.state.runs(task_dir)
                if args.command == "start" and runs:
                    raise Refusal("Task already has invocation evidence")
                if args.command == "resume":
                    if not runs:
                        raise Refusal("No existing session")
                    if authority["prior_invocation"] != runs[-1].name:
                        raise Refusal(
                            "Resume authorization is stale or already consumed"
                        )
                    # Already holding the lock; inspect's liveness probe must not be used here.
                    for previous in runs:
                        meta = self.state.read_json(previous / "invocation.json")
                        ev, malformed = self.state.events(previous / "events.jsonl")
                        outcome = self.state.outcome(previous)
                        threads = [
                            e.get("thread_id")
                            for e in ev
                            if e["type"] == "thread.started"
                        ]
                        ends = [
                            e
                            for e in ev
                            if e["type"] in ("turn.completed", "turn.failed")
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
                            raise Refusal(
                                "Prior invocation requires manual reconciliation"
                            )
                version = self.runtime.version()
                if version != "codex-cli 0.161.0":
                    raise Refusal("Codex CLI version unavailable or mismatched")
                prompt = self.state.read_prompt(Path(args.prompt))
                if (
                    not prompt.strip()
                    or prompt.startswith("-")
                    or "\x00" in prompt
                    or hashlib.sha256(prompt.encode()).hexdigest()
                    != authority["prompt_sha256"]
                ):
                    raise Refusal("Invalid prompt")
                run = task_dir / f"run-{len(runs) + 1:06d}"
                self.state.prepare_run(run, prompt)
                self.state.atomic(
                    run / "invocation.json",
                    {
                        **authority,
                        "started_at": self.runtime.now(),
                        "worktree_before": self.worktree_evidence(worktree),
                        "invocation": run.name,
                        "operator_uid": self.runtime.operator_uid(),
                        "codex_path": self.runtime.codex_path(),
                        "codex_version": version,
                    },
                )
                with launcher.launch(args, prompt, run, worktree) as process:
                    self.state.atomic(
                        run / "process.json",
                        {
                            "pid": process.pid,
                            "starttime": self.runtime.process_identity(process.pid),
                        },
                    )
                    rc = process.wait()
                self.state.atomic(
                    run / "outcome.json",
                    {
                        "exit_code": rc,
                        "ended_at": self.runtime.now(),
                        "worktree_after": self.worktree_evidence(worktree),
                    },
                )
        result = self.queries.inspect(run)
        return DispatchResult(
            {
                "task": args.task,
                "state": result["state"],
                "change_evidence": result["change_evidence"],
                "log_directory": str(run),
                "exit_code": rc,
                "note": "Exit is not proof of task completion; inspect status and reconcile independently.",
            },
            0 if rc == 0 else 1,
        )
