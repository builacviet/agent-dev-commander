import io
import tarfile

import pytest

from scripts import migrate_dispatch_state as migration


def bundle(entries=()):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as archive:
        root = tarfile.TarInfo(".")
        root.type = tarfile.DIRTYPE
        root.uid = root.gid = 1000
        root.mode = 0o700
        archive.addfile(root)
        for name, mode, uid, kind, data in entries:
            member = tarfile.TarInfo(name)
            member.type = kind
            member.mode = mode
            member.uid = uid
            member.gid = 1000
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    return output.getvalue()


def file(name, data=b"canary"):
    return name, 0o600, 1000, tarfile.REGTYPE, data


def test_manifest_detects_content_changes():
    first = migration.manifest(bundle([file("registry.lock", b"a")]))
    second = migration.manifest(bundle([file("registry.lock", b"b")]))
    assert first != second


@pytest.mark.parametrize(
    "entry",
    [
        file("../outside"),
        file("/absolute"),
        file("missing/child"),
        ("world-readable", 0o644, 1000, tarfile.REGTYPE, b"x"),
        ("wrong-owner", 0o600, 0, tarfile.REGTYPE, b"x"),
        ("link", 0o600, 1000, tarfile.SYMTYPE, b""),
    ],
)
def test_reject_unsafe_archive(entry):
    with pytest.raises(migration.MigrationError):
        migration.manifest(bundle([entry]))


def test_duplicate_path_refused():
    with pytest.raises(migration.MigrationError):
        migration.manifest(bundle([file("registry.lock"), file("./registry.lock")]))


def test_original_must_be_stopped(monkeypatch):
    monkeypatch.setattr(migration, "docker", lambda *_: b"a" * 64 + b" running")
    with pytest.raises(migration.MigrationError, match="stopped"):
        migration.stopped_source()


@pytest.mark.parametrize("destination", ["empty", "populated", "mismatch"])
def test_copy_only_empty_and_verify(monkeypatch, destination):
    original, helper = "a" * 64, "b" * 64
    source = bundle([file("registry.lock")])
    empty = bundle([file(".volume-init", b"")])
    populated = bundle([file("existing")])
    calls = []
    copied = False

    def fake_docker(*args, data=None):
        nonlocal copied
        calls.append(args)
        if args[0] == "run":
            return helper.encode()
        if args[:3] == ("exec", "-i", helper):
            assert data == source
            copied = True
        return b""

    def fake_archive(container):
        if container == original:
            return source
        if destination == "populated":
            return populated
        if not copied:
            return empty
        return populated if destination == "mismatch" else source

    monkeypatch.setattr(migration, "docker", fake_docker)
    monkeypatch.setattr(migration, "archive", fake_archive)
    monkeypatch.setattr(migration, "stopped_source", lambda: original)
    if destination == "empty":
        assert migration.migrate() == 1
        assert copied
    else:
        with pytest.raises(migration.MigrationError):
            migration.migrate()
        assert copied == (destination == "mismatch")
    assert calls[-1] == ("rm", "-f", helper)
    assert all(original not in args for args in calls)
    assert not any(args[:2] == ("volume", "rm") for args in calls)
