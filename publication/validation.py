"""Pure checks against independently supplied approval and verifier evidence.

The caller must authenticate the origin and currentness of these inputs and
supply trusted UTC epoch seconds. Constructing a record does not confer trust.
08B2 must provide custody, concurrent-mutation protection, real publication and
restart reconciliation. This module is not a filesystem isolation boundary.
"""

import re
from dataclasses import dataclass
from typing import Literal

from publication.snapshot import (
    MAX_FILES,
    Snapshot,
    TaskIdentity,
    ValidationError,
    canonical_path,
)


def _timestamp(value: int) -> None:
    if type(value) is not int or not 0 <= value <= 253402300799:
        raise ValidationError("invalid UTC epoch seconds")


@dataclass(frozen=True, slots=True)
class ApprovedScope:
    identity: TaskIdentity
    authorization_id: str
    allowed_paths: tuple[str, ...]
    approved_at: int
    expires_at: int

    def __post_init__(self) -> None:
        if type(self.identity) is not TaskIdentity:
            raise ValidationError("missing approved identity")
        if (
            type(self.authorization_id) is not str
            or re.fullmatch(r"[A-Za-z0-9_-]{1,128}", self.authorization_id) is None
        ):
            raise ValidationError("invalid authorization identifier")
        if (
            type(self.allowed_paths) is not tuple
            or not 1 <= len(self.allowed_paths) <= MAX_FILES
        ):
            raise ValidationError("approval must contain bounded exact paths")
        for path in self.allowed_paths:
            canonical_path(path)
        if len(set(self.allowed_paths)) != len(self.allowed_paths):
            raise ValidationError("duplicate approved paths")
        object.__setattr__(self, "allowed_paths", tuple(sorted(self.allowed_paths)))
        _timestamp(self.approved_at)
        _timestamp(self.expires_at)
        if self.approved_at >= self.expires_at:
            raise ValidationError("invalid authorization window")


@dataclass(frozen=True, slots=True)
class VerificationEvidence:
    """A trusted verifier's result for this entire scope and exact candidate."""

    scope: ApprovedScope
    digest: str
    result: Literal["passed", "failed", "ambiguous"]
    verified_at: int

    def __post_init__(self) -> None:
        if type(self.scope) is not ApprovedScope:
            raise ValidationError("missing evidence scope")
        if (
            type(self.digest) is not str
            or re.fullmatch(r"[0-9a-f]{64}", self.digest) is None
        ):
            raise ValidationError("invalid SHA-256 digest")
        if type(self.result) is not str or self.result not in {
            "passed",
            "failed",
            "ambiguous",
        }:
            raise ValidationError("unsupported verification result")
        _timestamp(self.verified_at)


def validate_publication(
    snapshot: Snapshot,
    approved_scope: ApprovedScope,
    evidence: VerificationEvidence,
    *,
    now: int,
) -> Snapshot:
    """Return the same immutable candidate only when every check succeeds.

    No worktree is read and no commands or external effects are performed.
    Approval expires at expires_at (exclusive). Evidence must originate within
    the current approval window, no later than the supplied validation time.
    Revocation/freshness of the supplied approval is the caller's obligation.
    """
    if (
        type(snapshot) is not Snapshot
        or type(approved_scope) is not ApprovedScope
        or type(evidence) is not VerificationEvidence
    ):
        raise ValidationError("missing or unsupported validation input")
    _timestamp(now)
    if snapshot.identity != approved_scope.identity:
        raise ValidationError("candidate identity differs from approval")
    if not approved_scope.approved_at <= now < approved_scope.expires_at:
        raise ValidationError("authorization is not current")
    if evidence.scope != approved_scope:
        raise ValidationError("verification is for a different authorization")
    if not approved_scope.approved_at <= evidence.verified_at <= now:
        raise ValidationError("verification is stale or future dated")
    if evidence.result != "passed":
        raise ValidationError("verification did not unambiguously pass")
    if any(
        change.path not in approved_scope.allowed_paths for change in snapshot.changes
    ):
        raise ValidationError("candidate contains an unauthorized path")
    if evidence.digest != snapshot.digest:
        raise ValidationError("candidate bytes differ from verified digest")
    return snapshot
