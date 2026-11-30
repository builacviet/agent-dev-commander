"""Synthetic offline coverage; no Git, network, credentials or worktree inputs."""

import builtins
import socket
import subprocess
from dataclasses import FrozenInstanceError, replace

import pytest

from publication.snapshot import (
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_PATH_BYTES,
    MAX_TOTAL_BYTES,
    FileChange,
    Snapshot,
    TaskIdentity,
    ValidationError,
    canonical_path,
)
from publication.validation import (
    ApprovedScope,
    VerificationEvidence,
    validate_publication,
)

IDENTITY = TaskIdentity(
    "SYNTHETIC-01", "example/synthetic", "a" * 40, "codex/synthetic-01", "coder[bot]"
)
SCOPE = ApprovedScope(
    IDENTITY, "approval-v1", ("src/a.py", "src/b.py", "src/c.py"), 100, 200
)


def candidate(*changes: FileChange) -> Snapshot:
    return Snapshot(
        IDENTITY, changes or (FileChange("src/a.py", "add", "100644", b"a"),)
    )


def verified(snapshot: Snapshot, scope: ApprovedScope = SCOPE) -> VerificationEvidence:
    return VerificationEvidence(scope, snapshot.digest, "passed", 120)


def check(snapshot: Snapshot, evidence: VerificationEvidence | None = None) -> Snapshot:
    return validate_publication(
        snapshot, SCOPE, evidence or verified(snapshot), now=150
    )


def test_positive_add_modify_delete_and_exact_return():
    snapshot = candidate(
        FileChange("src/c.py", "delete", "100755", None),
        FileChange("src/a.py", "add", "100644", b"\x00\xff\r\n"),
        FileChange("src/b.py", "modify", "100755", b""),
    )
    assert check(snapshot) is snapshot
    assert tuple(change.path for change in snapshot.changes) == SCOPE.allowed_paths


def test_digest_is_order_independent():
    changes = (
        FileChange("src/a.py", "add", "100644", b"a"),
        FileChange("src/b.py", "delete", "100755", None),
    )
    assert candidate(*changes) == candidate(*reversed(changes))
    assert candidate(*changes).digest == candidate(*reversed(changes)).digest


def test_digest_fixed_vector():
    # Canonical v1 framing: domain, 8-byte header length, JSON header, byte
    # marker, 8-byte content length, exact bytes. Pinned independently below.
    assert (
        candidate().digest
        == "a170c8595ce4f6cea0e254eb92a2fae7f1fb93427f5bcbfe812ca0a77f9fb2c6"
    )


@pytest.mark.parametrize(
    "change",
    [
        FileChange("src/b.py", "add", "100644", b"a"),
        FileChange("src/a.py", "modify", "100644", b"a"),
        FileChange("src/a.py", "add", "100755", b"a"),
        FileChange("src/a.py", "add", "100644", b"A"),
        FileChange("src/a.py", "add", "100644", b"a\n"),
        FileChange("src/a.py", "delete", "100644", None),
    ],
)
def test_every_candidate_change_invalidates_verification(change):
    original = candidate()
    altered = candidate(change)
    assert original.digest != altered.digest
    with pytest.raises(ValidationError, match="verified digest"):
        check(altered, verified(original))


def test_deletion_empty_file_and_record_boundaries_are_distinct():
    assert (
        candidate(FileChange("src/a.py", "delete", "100644", None)).digest
        != candidate(FileChange("src/a.py", "add", "100644", b"")).digest
    )
    assert (
        candidate(FileChange("src/a.py", "add", "100644", b"ab")).digest
        != candidate(
            FileChange("src/a.py", "add", "100644", b"a"),
            FileChange("src/b.py", "add", "100644", b"b"),
        ).digest
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("task_id", "OTHER-01"),
        ("repository", "example/other"),
        ("base_sha", "b" * 40),
        ("branch", "codex/other"),
        ("actor", "other[bot]"),
    ],
)
def test_identity_mismatch(field, value):
    snapshot = replace(candidate(), identity=replace(IDENTITY, **{field: value}))
    with pytest.raises(ValidationError, match="identity"):
        check(snapshot)


@pytest.mark.parametrize(
    "field,value",
    [
        ("task_id", ""),
        ("task_id", "task with whitespace"),
        ("repository", "https://example/repo"),
        ("base_sha", "a" * 39),
        ("base_sha", "A" * 40),
        ("branch", "main"),
        ("branch", "codex/a//b"),
        ("branch", "codex/a/"),
        ("actor", ""),
        ("actor", "x" * 161),
        ("actor", None),
    ],
)
def test_malformed_identity(field, value):
    with pytest.raises(ValidationError):
        replace(IDENTITY, **{field: value})


@pytest.mark.parametrize(
    "path",
    [
        "",
        "/src/a.py",
        "../a.py",
        "src/../a.py",
        "./src/a.py",
        "src/./a.py",
        "src//a.py",
        "src/a.py/",
        "C:/a.py",
        "src\\a.py",
        "a\x00b",
        "a\nb",
        "a\tb",
        "src/a b",
        "src/caf\u00e9.py",
        "%2e%2e/a.py",
        ".git/config",
        "src/.GIT/config",
        ".git",
        ".hg/store",
        ".svn/config",
        "credentials/x",
        "src/secrets/x",
        ".secret/key",
        ".secrets/key",
        ".env",
        ".env.local",
        "src/prod.env",
        "src/.env",
        "src/key.pem",
        "src/key.KEY",
        "src/key.p12",
        "src/key.pfx",
        "src/auth.json",
        ".aws/config",
        ".ssh/config",
        ".gnupg/x",
        ".codex/auth.json",
        ".desktop-commander/config",
        ".runtime",
        ".runtime/state.json",
        "src/.runtime/state.json",
        ".RUNTIME/state.json",
        "src/.RuNtImE/state.json",
        ".netrc",
        ".npmrc",
        ".pypirc",
        "src/id_rsa",
        "src/id_ed25519",
        "a" * (MAX_PATH_BYTES + 1),
        None,
        b"src/a.py",
    ],
)
def test_disallowed_paths_rejected_even_if_claimed_approved(path):
    with pytest.raises(ValidationError):
        FileChange(path, "add", "100644", b"x")
    with pytest.raises(ValidationError):
        replace(SCOPE, allowed_paths=(path,))


@pytest.mark.parametrize(
    "path", ["src/a.py", "docs/README.md", ".github/example.yml", "a" * MAX_PATH_BYTES]
)
def test_canonical_path_unchanged(path):
    assert canonical_path(path) == path


def test_unauthorized_path_and_prefix_are_rejected():
    for path in ("other.py", "src/a.py/child", "src/a.py.bak"):
        with pytest.raises(ValidationError, match="unauthorized"):
            check(candidate(FileChange(path, "add", "100644", b"x")))


@pytest.mark.parametrize("mode", ["120000", "160000", "040000", "100600", 100644, None])
def test_unsupported_file_modes(mode):
    with pytest.raises(ValidationError, match="mode"):
        FileChange("src/a.py", "add", mode, b"x")


@pytest.mark.parametrize("kind", ["rename", "copy", "symlink", "ADD", None, []])
def test_unsupported_change_types(kind):
    with pytest.raises(ValidationError, match="change type"):
        FileChange("src/a.py", kind, "100644", b"x")


@pytest.mark.parametrize("content", [bytearray(b"x"), memoryview(b"x"), "x", None])
def test_mutable_or_nonbyte_content(content):
    with pytest.raises(ValidationError, match="immutable bytes"):
        FileChange("src/a.py", "add", "100644", content)


def test_deletion_requires_none_and_regular_mode():
    with pytest.raises(ValidationError, match="deletion"):
        FileChange("src/a.py", "delete", "100644", b"")
    with pytest.raises(ValidationError, match="mode"):
        FileChange("src/a.py", "delete", "120000", None)


def test_duplicate_empty_and_mutable_snapshots():
    change = candidate().changes[0]
    for changes in ((), [], [change], (change, change), (None,)):
        with pytest.raises(ValidationError):
            Snapshot(IDENTITY, changes)
    with pytest.raises(ValidationError):
        Snapshot(None, (change,))


def test_snapshot_limits_at_and_above_boundaries():
    content = b"x" * MAX_FILE_BYTES
    FileChange("src/a.py", "add", "100644", content)
    with pytest.raises(ValidationError):
        FileChange("src/a.py", "add", "100644", content + b"x")
    changes = tuple(
        FileChange(f"src/{i}.py", "add", "100644", b"") for i in range(MAX_FILES + 1)
    )
    assert len(Snapshot(IDENTITY, changes[:MAX_FILES]).changes) == MAX_FILES
    with pytest.raises(ValidationError):
        Snapshot(IDENTITY, changes)
    full = tuple(
        FileChange(f"src/{i}.py", "add", "100644", content)
        for i in range(MAX_TOTAL_BYTES // MAX_FILE_BYTES)
    )
    Snapshot(IDENTITY, full)
    with pytest.raises(ValidationError, match="total byte"):
        Snapshot(IDENTITY, full + (FileChange("src/extra.py", "add", "100644", b"x"),))


@pytest.mark.parametrize("digest", ["", "a" * 63, "a" * 65, "A" * 64, "g" * 64, None])
def test_malformed_verification_digest(digest):
    with pytest.raises(ValidationError, match="digest"):
        replace(verified(candidate()), digest=digest)


def test_well_formed_wrong_digest():
    with pytest.raises(ValidationError, match="verified digest"):
        check(candidate(), replace(verified(candidate()), digest="0" * 64))


@pytest.mark.parametrize("result", ["failed", "ambiguous"])
def test_failed_or_ambiguous_verification(result):
    with pytest.raises(ValidationError, match="unambiguously"):
        check(candidate(), replace(verified(candidate()), result=result))


@pytest.mark.parametrize("result", ["", "PASS", True, None, []])
def test_unknown_verification_result(result):
    with pytest.raises(ValidationError):
        replace(verified(candidate()), result=result)


@pytest.mark.parametrize("argument", ["snapshot", "approved_scope", "evidence"])
def test_missing_inputs(argument):
    args = {
        "snapshot": candidate(),
        "approved_scope": SCOPE,
        "evidence": verified(candidate()),
    }
    args[argument] = None
    with pytest.raises(ValidationError, match="input"):
        validate_publication(**args, now=150)


@pytest.mark.parametrize(
    "field,value",
    [
        ("authorization_id", "approval-v2"),
        ("allowed_paths", ("src/a.py",)),
        ("approved_at", 101),
        ("expires_at", 199),
        ("identity", replace(IDENTITY, actor="other[bot]")),
    ],
)
def test_evidence_binds_entire_current_approval(field, value):
    old_scope = replace(SCOPE, **{field: value})
    with pytest.raises(ValidationError, match="different authorization"):
        check(candidate(), verified(candidate(), old_scope))


@pytest.mark.parametrize("now", [99, 200, 201])
def test_authorization_not_yet_valid_or_expired(now):
    with pytest.raises(ValidationError, match="not current"):
        validate_publication(candidate(), SCOPE, verified(candidate()), now=now)


@pytest.mark.parametrize("verified_at", [99, 151, 200])
def test_stale_or_future_evidence(verified_at):
    with pytest.raises(ValidationError, match="stale or future"):
        check(candidate(), replace(verified(candidate()), verified_at=verified_at))


def test_time_window_boundaries_are_explicit():
    for now, verified_at in ((100, 100), (199, 100), (199, 199)):
        snapshot = candidate()
        assert (
            validate_publication(
                snapshot,
                SCOPE,
                replace(verified(snapshot), verified_at=verified_at),
                now=now,
            )
            is snapshot
        )


@pytest.mark.parametrize("timestamp", [-1, True, 150.0, "150", None, 253402300800])
def test_invalid_times_rejected(timestamp):
    with pytest.raises(ValidationError):
        replace(SCOPE, approved_at=timestamp)
    with pytest.raises(ValidationError):
        replace(SCOPE, expires_at=timestamp)
    with pytest.raises(ValidationError):
        replace(verified(candidate()), verified_at=timestamp)
    with pytest.raises(ValidationError):
        validate_publication(candidate(), SCOPE, verified(candidate()), now=timestamp)


@pytest.mark.parametrize(
    "changes",
    [
        {"identity": None},
        {"authorization_id": ""},
        {"authorization_id": "x" * 129},
        {"allowed_paths": ()},
        {"allowed_paths": ["src/a.py"]},
        {"allowed_paths": ("src/a.py", "src/a.py")},
        {"allowed_paths": tuple(f"src/{i}.py" for i in range(MAX_FILES + 1))},
        {"approved_at": 200},
        {"expires_at": 99},
    ],
)
def test_malformed_approval(changes):
    with pytest.raises(ValidationError):
        replace(SCOPE, **changes)


def test_evidence_requires_scope():
    with pytest.raises(ValidationError):
        replace(verified(candidate()), scope=None)


def test_approval_path_order_is_immaterial_and_input_is_unchanged():
    paths = tuple(reversed(SCOPE.allowed_paths))
    scope = replace(SCOPE, allowed_paths=paths)
    assert paths == ("src/c.py", "src/b.py", "src/a.py")
    assert scope == SCOPE
    assert validate_publication(candidate(), scope, verified(candidate()), now=150)


def test_immutable_inputs_and_no_external_effects(monkeypatch):
    source = bytearray(b"a")
    snapshot = candidate(FileChange("src/a.py", "add", "100644", bytes(source)))
    evidence = verified(snapshot)
    original_digest = snapshot.digest
    source[:] = b"b"
    for record, field, value in (
        (snapshot, "changes", ()),
        (snapshot.changes[0], "content", b"changed"),
        (IDENTITY, "actor", "changed"),
        (SCOPE, "allowed_paths", ()),
        (evidence, "digest", "0" * 64),
    ):
        with pytest.raises(FrozenInstanceError):
            setattr(record, field, value)

    def forbidden(*args, **kwargs):
        pytest.fail("validation attempted external I/O")

    with monkeypatch.context() as patch:
        patch.setattr(builtins, "open", forbidden)
        patch.setattr(socket, "socket", forbidden)
        patch.setattr(subprocess, "Popen", forbidden)
        assert check(snapshot, evidence) is snapshot
        with pytest.raises(ValidationError):
            check(candidate(FileChange("src/a.py", "add", "100644", b"b")), evidence)
    assert snapshot.digest == original_digest
    assert snapshot.changes[0].content == b"a"
