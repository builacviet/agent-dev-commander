"""Bounded immutable publication candidates; no filesystem or publication I/O.

Paths use a deliberately narrow ASCII, relative POSIX spelling. The denylist
covers named credential locations and formats, not secrets embedded in content.
Only regular files are supported; deletions retain the previous regular mode.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Literal

MAX_FILES = 128
MAX_FILE_BYTES = 1024 * 1024
MAX_TOTAL_BYTES = 8 * MAX_FILE_BYTES
MAX_PATH_BYTES = 240

ChangeType = Literal["add", "modify", "delete"]
FileMode = Literal["100644", "100755"]


class ValidationError(ValueError):
    """The candidate or its supplied authority cannot be accepted."""


def canonical_path(path: str) -> str:
    """Require canonical spelling; never normalize an unauthorized alias."""
    if (
        type(path) is not str
        or not 1 <= len(path) <= MAX_PATH_BYTES
        or re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*", path) is None
    ):
        raise ValidationError("invalid relative path")
    parts = path.lower().split("/")
    forbidden = {
        ".git",
        ".hg",
        ".svn",
        ".secret",
        ".secrets",
        "secrets",
        "credentials",
        ".aws",
        ".ssh",
        ".gnupg",
        ".codex",
        ".desktop-commander",
        ".runtime",
        ".netrc",
        ".npmrc",
        ".pypirc",
        "auth.json",
        "id_rsa",
        "id_ed25519",
    }
    for part in parts:
        if (
            part in {".", ".."}
            or part in forbidden
            or part.startswith(".env")
            or part.endswith((".env", ".pem", ".key", ".p12", ".pfx"))
        ):
            raise ValidationError("forbidden path component")
    return path


@dataclass(frozen=True, slots=True)
class TaskIdentity:
    task_id: str
    repository: str
    base_sha: str
    branch: str
    actor: str

    def __post_init__(self) -> None:
        patterns = (
            (self.task_id, r"[A-Z0-9][A-Z0-9-]{0,127}"),
            (self.repository, r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+"),
            (self.base_sha, r"[0-9a-f]{40}"),
            (self.branch, r"codex/[a-z0-9][a-z0-9/-]*"),
            (self.actor, r"[A-Za-z0-9][A-Za-z0-9_\[\]-]*"),
        )
        for value, pattern in patterns:
            if (
                type(value) is not str
                or not 1 <= len(value) <= 160
                or re.fullmatch(pattern, value) is None
            ):
                raise ValidationError("invalid task identity")
        if "//" in self.branch or self.branch.endswith("/"):
            raise ValidationError("invalid branch")


@dataclass(frozen=True, slots=True)
class FileChange:
    path: str
    change: ChangeType
    mode: FileMode
    content: bytes | None

    def __post_init__(self) -> None:
        canonical_path(self.path)
        if type(self.change) is not str or self.change not in {
            "add",
            "modify",
            "delete",
        }:
            raise ValidationError("unsupported change type")
        if type(self.mode) is not str or self.mode not in {"100644", "100755"}:
            raise ValidationError("unsupported file mode")
        if self.change == "delete":
            if self.content is not None:
                raise ValidationError("deletion must have no content")
        elif type(self.content) is not bytes or len(self.content) > MAX_FILE_BYTES:
            raise ValidationError("content must be bounded immutable bytes")


@dataclass(frozen=True, slots=True)
class Snapshot:
    identity: TaskIdentity
    changes: tuple[FileChange, ...]

    def __post_init__(self) -> None:
        if type(self.identity) is not TaskIdentity:
            raise ValidationError("missing task identity")
        if type(self.changes) is not tuple or not 1 <= len(self.changes) <= MAX_FILES:
            raise ValidationError("snapshot must contain a bounded immutable tuple")
        if any(type(change) is not FileChange for change in self.changes):
            raise ValidationError("unsupported snapshot record")
        paths = [change.path for change in self.changes]
        if len(set(paths)) != len(paths):
            raise ValidationError("duplicate paths")
        if sum(len(change.content or b"") for change in self.changes) > MAX_TOTAL_BYTES:
            raise ValidationError("snapshot exceeds total byte limit")
        object.__setattr__(
            self, "changes", tuple(sorted(self.changes, key=lambda change: change.path))
        )

    @property
    def digest(self) -> str:
        """SHA-256 of versioned, length-framed canonical records and exact bytes.

        Identity is separately bound by validation; this digest identifies the
        file candidate. A deletion is distinct from an empty regular file.
        """
        digest = hashlib.sha256(b"commander-snapshot-v1\0")
        for change in self.changes:
            header = json.dumps(
                [change.path, change.change, change.mode], separators=(",", ":")
            ).encode("ascii")
            content = change.content or b""
            digest.update(len(header).to_bytes(8, "big"))
            digest.update(header)
            digest.update(b"D" if change.content is None else b"B")
            digest.update(len(content).to_bytes(8, "big"))
            digest.update(content)
        return digest.hexdigest()
