"""Synthetic Docker context and installed inventory checks; never copy local config."""

import argparse
import hashlib
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROBE_FILES = {
    "app/commander/packaging_probe.py": "VALUE = 'synthetic runtime module'\n",
    "app/commander/interfaces/monitor/static/packaging_probe.txt": "runtime asset\n",
}
EXCLUDED_FILES = (
    "credentials/github/github.env",
    "credentials/github/github-app.pem",
    "credentials/notion/notion.env",
    ".env",
    ".env.private",
    "secret.env",
    "private.pem",
    "private.key",
    "id_ed25519",
    ".git/config",
    ".worktrees/task/private.txt",
    "callback/private.txt",
    ".secret/private.txt",
    "secrets/private.txt",
    "__pycache__/fixture.pyc",
    ".pytest_cache/private.txt",
    ".ruff_cache/private.txt",
    ".mypy_cache/private.txt",
    ".cache/private.txt",
    ".venv/private.txt",
    "venv/private.txt",
    "node_modules/private.txt",
    "tests/fixture.py",
    "docs/private.txt",
    ".github/private.txt",
    ".agents/private.txt",
    ".codex/private.txt",
    ".aws/private.txt",
    ".idea/private.txt",
    ".vscode/private.txt",
    "state/private.txt",
    ".local/private.txt",
    ".runtime/private.txt",
    "logs/private.txt",
    "private.log",
    "events.jsonl",
    "dist/private.txt",
    "build/private.txt",
    "package.egg-info/private.txt",
)


def runtime_files():
    """Only known runtime source roots are read; never inspect root local state."""
    return [
        *(ROOT / "app/commander").rglob("*.py"),
        *(ROOT / "app/commander/interfaces/monitor/static").glob("*.*"),
        ROOT / "app/scripts/codex_dispatch.py",
        ROOT / "app/scripts/commander_monitor.py",
        ROOT / "app/scripts/one_command_dispatch.py",
        ROOT / "app/entrypoint.sh",
    ]


def prepare(destination):
    destination.mkdir()  # Require a new disposable directory, never overwrite.
    for source in [ROOT / "Dockerfile", ROOT / ".dockerignore", *runtime_files()]:
        target = destination / source.relative_to(ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    for name, body in PROBE_FILES.items():
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body)
    for prefix in ("", "app/commander/", "app/scripts/"):
        for name in EXCLUDED_FILES:
            target = destination / (prefix + name)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("SYNTHETIC_EXCLUDED_SENTINEL\n")
    for name in (
        "scripts/migrate_dispatch_state.py",
        "security/fixture.json",
        "AGENTS.md",
        "README.md",
        "pytest.ini",
        "compose.yaml",
    ):
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("SYNTHETIC_EXCLUDED_SENTINEL\n")


def expected_runtime():
    result = {
        path.relative_to(ROOT / "app").as_posix(): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in runtime_files()
        if path.name != "entrypoint.sh"
    }
    for name, body in PROBE_FILES.items():
        result[name.removeprefix("app/")] = hashlib.sha256(body.encode()).hexdigest()
    return result


def inventory():
    installed = Path("/opt/commander-monitor")
    assert installed.is_dir()
    files = {}
    for path in installed.rglob("*"):
        assert not path.is_symlink(), path
        if path.is_file():
            files[path.relative_to(installed).as_posix()] = hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
    return {
        "runtime": files,
        "entrypoint": hashlib.sha256(
            Path("/usr/local/bin/entrypoint.sh").read_bytes()
        ).hexdigest(),
    }


def verify_image(path):
    actual = json.loads(path.read_text())
    assert actual["runtime"] == expected_runtime(), actual
    entrypoint = (ROOT / "app/entrypoint.sh").read_bytes().replace(b"\r\n", b"\n")
    assert actual["entrypoint"] == hashlib.sha256(entrypoint).hexdigest()
    print("Installed runtime inventory and entrypoint hashes: PASS")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "inventory", "verify-image"))
    parser.add_argument("path", nargs="?", type=Path)
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.path)
    elif args.command == "inventory":
        print(json.dumps(inventory(), sort_keys=True))
    else:
        verify_image(args.path)
