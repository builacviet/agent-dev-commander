"""Migrate a stopped Commander's private registry to its empty named volume.

Run on the Docker host after building the new image, before recreating the
original container. No raw archive bytes are printed or stored on the host.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import re
import subprocess
import tarfile
from pathlib import PurePosixPath

ROOT = "/home/node/.local/state/commander-dispatch"
VOLUME = "agent-dev-commander-dispatch-state"
SOURCE = "agent-dev-commander"
IMAGE = "agent-dev-commander:0.1.0"
MAX_ARCHIVE = 256 * 1024 * 1024
NODE_ID = 1000
MARKER = ".volume-init"
CONTAINER_ID = re.compile(r"[0-9a-f]{64}")


class MigrationError(RuntimeError):
    pass


def docker(*args: str, data: bytes | None = None) -> bytes:
    result = subprocess.run(
        ["docker", *args],
        input=data,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if result.returncode:
        raise MigrationError(f"Docker {args[0]} failed")
    return result.stdout


def archive(container: str) -> bytes:
    with subprocess.Popen(
        ["docker", "cp", "-a", f"{container}:{ROOT}/.", "-"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as process:
        assert process.stdout is not None
        data = process.stdout.read(MAX_ARCHIVE + 1)
        if len(data) > MAX_ARCHIVE:
            process.kill()
            raise MigrationError(
                "Registry archive exceeds 256 MiB; manual backup required"
            )
        if process.wait():
            raise MigrationError("Registry archive read failed")
    return data


def manifest(data: bytes) -> dict:
    """Reject non-private files, links, special files and unsafe archive paths."""
    result = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as bundle:
            for item in bundle:
                path = PurePosixPath(item.name)
                name = str(path)
                if (
                    not item.name
                    or path.is_absolute()
                    or ".." in path.parts
                    or "\\" in item.name
                    or name in result
                    or item.uid != NODE_ID
                    or item.gid != NODE_ID
                    or not (item.isdir() or item.isreg())
                    or item.issparse()
                    or item.mode != (0o700 if item.isdir() else 0o600)
                ):
                    raise MigrationError("Unsafe registry archive")
                digest = None
                if item.isreg():
                    stream = bundle.extractfile(item)
                    if stream is None:
                        raise MigrationError("Unreadable registry file")
                    with stream:
                        digest = hashlib.file_digest(stream, "sha256").hexdigest()
                result[name] = (item.isdir(), item.mode, item.uid, item.gid, digest)
    except (tarfile.TarError, OSError, ValueError) as exc:
        raise MigrationError("Invalid registry archive") from exc
    if result.get(".") != (True, 0o700, NODE_ID, NODE_ID, None):
        raise MigrationError("Missing private registry root")
    for name in result.keys() - {"."}:
        parent = str(PurePosixPath(name).parent)
        if not result.get(parent, (False,))[0]:
            raise MigrationError("Archive parent directory missing")
    return result


def stopped_source() -> str:
    output = docker("inspect", "--format", "{{.Id}} {{.State.Status}}", SOURCE)
    fields = output.decode("ascii").strip().split()
    if (
        len(fields) != 2
        or not CONTAINER_ID.fullmatch(fields[0])
        or fields[1] != "exited"
    ):
        raise MigrationError("Original Commander must exist and be stopped")
    return fields[0]


def migrate() -> int:
    source = stopped_source()
    source_data = archive(source)
    expected = manifest(source_data)
    # Inspect source before creating or writing a destination.
    if stopped_source() != source:
        raise MigrationError("Original container changed")
    docker("volume", "create", VOLUME)
    helper = (
        docker(
            "run",
            "-d",
            "--network",
            "none",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--mount",
            f"type=volume,src={VOLUME},dst={ROOT}",
            "--entrypoint",
            "/bin/sleep",
            IMAGE,
            "infinity",
        )
        .decode("ascii")
        .strip()
    )
    if not CONTAINER_ID.fullmatch(helper):
        raise MigrationError("Migration helper identity unavailable; inspect manually")
    try:
        current = manifest(archive(helper))
        empty_marker = (
            False,
            0o600,
            NODE_ID,
            NODE_ID,
            hashlib.sha256(b"").hexdigest(),
        )
        if current.keys() - {".", MARKER} or (
            MARKER in current and current[MARKER] != empty_marker
        ):
            raise MigrationError("Destination already contains data; never overwrite")
        if stopped_source() != source:
            raise MigrationError("Original container changed")
        if MARKER in current:
            docker("exec", helper, "rm", "--", f"{ROOT}/{MARKER}")
        docker(
            "exec",
            "-i",
            helper,
            "tar",
            "-xpf",
            "-",
            "--no-same-owner",
            "--keep-old-files",
            "-C",
            ROOT,
            data=source_data,
        )
        if manifest(archive(helper)) != expected:
            raise MigrationError("Destination verification failed")
        if stopped_source() != source or manifest(archive(source)) != expected:
            raise MigrationError("Original registry changed during migration")
    finally:
        # Only the credential-free helper is removed. Never remove the source
        # or any volume, including a partially copied destination.
        docker("rm", "-f", helper)
    return len(expected) - 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--confirm-stopped",
        action="store_true",
        help="Confirm dispatch is paused and the original container is stopped",
    )
    args = parser.parse_args()
    if not args.confirm_stopped:
        parser.error("--confirm-stopped is required")
    try:
        count = migrate()
    except (MigrationError, OSError, UnicodeError) as exc:
        print(f"Migration refused: {exc}. Keep the original container; inspect state.")
        return 1
    print(f"Verified {count} registry entries in {VOLUME}. Original retained.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
