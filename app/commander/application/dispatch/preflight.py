"""Layer: Application.
Responsibility: Verify assignment and authorization before dispatch lifecycle effects.
Dependencies: application refusal contract, typed evidence ports, standard library.
"""

import re
from dataclasses import dataclass, fields
from typing import Protocol

from commander.application.dispatch.evidence import ReadRefusal


@dataclass(frozen=True)
class StartAssignment:
    task: str
    repository: str
    base: str
    branch: str
    worktree: str
    model: str
    effort: str
    network: str
    prompt: str
    authorization: str


@dataclass(frozen=True)
class ResumeAssignment(StartAssignment):
    session: str


@dataclass(frozen=True)
class AssignmentBinding:
    task: str
    repository: str
    base: str
    branch: str
    worktree: str
    model: str
    effort: str
    network: str
    reviewer: str
    operation: str
    prompt_sha256: str


@dataclass(frozen=True)
class AuthorizationEvidence:
    approved: bool
    binding: AssignmentBinding | None
    session: str | None
    prior_invocation: str | None


@dataclass(frozen=True)
class VerifiedAssignment:
    binding: AssignmentBinding
    session: str | None = None
    prior_invocation: str | None = None


@dataclass(frozen=True)
class WorktreeRegistration:
    registered: bool
    dedicated: bool


class IWorktreeReader(Protocol):
    def resolve(self, reference: str) -> str: ...
    def root(self, worktree: str) -> str: ...
    def branch(self, worktree: str) -> str: ...
    def origin(self, worktree: str) -> str: ...
    def registration(self, worktree: str, branch: str) -> WorktreeRegistration: ...
    def dirty(self, worktree: str) -> bool: ...
    def head(self, worktree: str) -> str: ...
    def require_ancestor(self, worktree: str, base: str) -> None: ...


class IAuthorizationReader(Protocol):
    def read(self, reference: str) -> AuthorizationEvidence: ...
    def prompt_digest(self, reference: str) -> str: ...


class AssignmentPreflight:
    def __init__(
        self, worktrees: IWorktreeReader, authorization: IAuthorizationReader
    ) -> None:
        self.worktrees = worktrees
        self.authorization = authorization

    def execute(
        self, request: StartAssignment | ResumeAssignment
    ) -> VerifiedAssignment:
        # CLI shape checks are also required for directly called application inputs.
        if not isinstance(request, (StartAssignment, ResumeAssignment)) or any(
            not isinstance(getattr(request, field.name), str)
            for field in fields(request)
        ):
            raise ReadRefusal("Invalid assignment input")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}", request.task):
            raise ReadRefusal("Invalid task ID")
        if not re.fullmatch(r"[0-9a-f]{40}", request.base):
            raise ReadRefusal("Invalid base")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", request.repository):
            raise ReadRefusal("Invalid repository")
        if not request.branch.startswith("codex/") or not re.fullmatch(
            r"codex/[A-Za-z0-9._/-]+", request.branch
        ):
            raise ReadRefusal("Invalid task branch")
        if request.network not in ("true", "false"):
            raise ReadRefusal("Invalid network")
        worktree = self.worktrees.resolve(request.worktree)
        if self.worktrees.root(worktree) != worktree:
            raise ReadRefusal("Worktree mismatch")
        if self.worktrees.branch(worktree) != request.branch:
            raise ReadRefusal("Branch mismatch")
        remote = self.worktrees.origin(worktree)
        if remote not in (
            f"https://github.com/{request.repository}.git",
            f"https://github.com/{request.repository}",
            f"git@github.com:{request.repository}.git",
        ):
            raise ReadRefusal("Repository mismatch")
        registration = self.worktrees.registration(worktree, request.branch)
        if not registration.registered:
            raise ReadRefusal("Dedicated worktree not registered")
        if not registration.dedicated:
            raise ReadRefusal("Dedicated worktree required")
        resume = isinstance(request, ResumeAssignment)
        if not resume and self.worktrees.dirty(worktree):
            raise ReadRefusal("Start requires a clean worktree")
        if not resume and self.worktrees.head(worktree) != request.base:
            raise ReadRefusal("Start requires exact base HEAD")
        self.worktrees.require_ancestor(worktree, request.base)
        record = self.authorization.read(request.authorization)
        binding = AssignmentBinding(
            request.task,
            request.repository,
            request.base,
            request.branch,
            worktree,
            request.model,
            request.effort,
            request.network,
            "auto_review",
            "resume" if resume else "start",
            self.authorization.prompt_digest(request.prompt),
        )
        session = previous = None
        if resume:
            if not re.fullmatch(
                r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
                request.session,
            ):
                raise ReadRefusal("Invalid session ID")
            session = request.session
            previous = record.prior_invocation
            if previous is None or not re.fullmatch(r"run-[0-9]{6}", previous):
                raise ReadRefusal(
                    "Resume authorization must identify the prior invocation"
                )
        if (
            record.binding != binding
            or not record.approved
            or (resume and record.session != session)
        ):
            raise ReadRefusal("Authorization record does not match invocation")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}", request.model):
            raise ReadRefusal("Invalid model")
        if request.effort not in (
            "none",
            "minimal",
            "low",
            "medium",
            "high",
            "xhigh",
            "max",
            "ultra",
        ):
            raise ReadRefusal("Invalid effort")
        return VerifiedAssignment(binding, session, previous)
