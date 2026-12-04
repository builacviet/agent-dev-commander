"""Frozen validate() from approved BASE 3047e86bfbc38be36497e85503dc0c44c3602bdf.

Golden behavior only; helpers imported below are unchanged by this extraction.
"""

import argparse
import hashlib
import re
from pathlib import Path

from commander.application.dispatch.evidence import ReadRefusal as Refusal
from commander.infrastructure.dispatch.execution import git
from commander.infrastructure.dispatch.invocation_reader import read_json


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
