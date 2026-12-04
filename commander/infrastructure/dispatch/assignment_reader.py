"""Layer: Infrastructure.
Responsibility: Read resolved Git/worktree and authorization/prompt evidence.
Dependencies: application preflight contracts and standard library.
"""

import hashlib
import json
import subprocess
from dataclasses import fields
from pathlib import Path

from commander.application.dispatch.evidence import ReadRefusal
from commander.application.dispatch.preflight import (
    AssignmentBinding,
    AuthorizationEvidence,
    WorktreeRegistration,
)


def _git(worktree: str, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", worktree, *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    if result.returncode:
        raise ReadRefusal("Git verification failed")
    return result.stdout.strip()


class GitWorktreeReader:
    def resolve(self, reference: str) -> str:
        return str(Path(reference).resolve(strict=True))

    def root(self, worktree: str) -> str:
        return _git(worktree, "rev-parse", "--show-toplevel")

    def branch(self, worktree: str) -> str:
        return _git(worktree, "branch", "--show-current")

    def origin(self, worktree: str) -> str:
        return _git(worktree, "remote", "get-url", "origin")

    def registration(self, worktree: str, branch: str) -> WorktreeRegistration:
        listing = _git(worktree, "worktree", "list", "--porcelain").split("\n\n")
        return WorktreeRegistration(
            registered=any(
                f"worktree {worktree}\n" in block + "\n"
                and f"branch refs/heads/{branch}" in block
                for block in listing
            ),
            dedicated=len(listing) >= 2
            and listing[0].splitlines()[0] != f"worktree {worktree}",
        )

    def dirty(self, worktree: str) -> bool:
        return bool(_git(worktree, "status", "--porcelain"))

    def head(self, worktree: str) -> str:
        return _git(worktree, "rev-parse", "HEAD")

    def require_ancestor(self, worktree: str, base: str) -> None:
        _git(worktree, "merge-base", "--is-ancestor", base, "HEAD")


class FileAuthorizationReader:
    def read(self, reference: str) -> AuthorizationEvidence:
        try:
            record = json.loads(Path(reference).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ReadRefusal("Missing or invalid record") from exc
        if not isinstance(record, dict):
            raise ReadRefusal("Invalid record")
        names = tuple(field.name for field in fields(AssignmentBinding))
        # A non-string cannot match any CLI binding string. Normalize it without
        # refusing early: prompt/session failures must retain their precedence.
        binding = (
            AssignmentBinding(**{name: record[name] for name in names})
            if all(isinstance(record.get(name), str) for name in names)
            else None
        )
        return AuthorizationEvidence(
            record.get("approved") is True,
            binding,
            record.get("session") if isinstance(record.get("session"), str) else None,
            record.get("prior_invocation")
            if isinstance(record.get("prior_invocation"), str)
            else None,
        )

    def prompt_digest(self, reference: str) -> str:
        return hashlib.sha256(Path(reference).read_bytes()).hexdigest()
