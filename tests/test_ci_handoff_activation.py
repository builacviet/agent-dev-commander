"""Synthetic Compose configuration checks; no engine, stack or real secrets."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(
    shutil.which("docker") is None, reason="Docker Compose CLI unavailable locally"
)
def test_compose_does_not_forward_automation_settings(tmp_path):
    # Render from a fresh project directory so Compose cannot load the checkout's
    # private .env or credential files. config never starts or contacts the engine.
    shutil.copyfile(ROOT / "compose.yaml", tmp_path / "compose.yaml")
    keys = (
        "GITHUB_AUTOMATION_APP_ID",
        "GITHUB_AUTOMATION_INSTALLATION_ID",
        "GITHUB_AUTOMATION_PEM_PATH",
        "NOTION_AUTOMATION_TOKEN",
    )
    for provider in ("github", "notion"):
        directory = tmp_path / "credentials" / provider
        directory.mkdir(parents=True)
        (directory / f"{provider}.env").write_text(
            "\n".join(f"{key}=synthetic-must-not-enter-container" for key in keys)
            + "\nNOTION_CODER_TOKEN=synthetic-coder\n"
        )
    config = tmp_path / "docker-config"
    config.mkdir()
    # Docker Desktop installs Compose beside its CLI. Keep plugin discovery
    # working with an empty synthetic config instead of reading the user's config.
    binary = Path(shutil.which("docker")).resolve()
    (config / "config.json").write_text(
        json.dumps(
            {
                "cliPluginsExtraDirs": [str(binary.parent.parent / "cli-plugins")],
            }
        )
    )
    result = subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            str(tmp_path / "compose.yaml"),
            "config",
            "--format",
            "json",
        ],
        cwd=tmp_path,
        env={
            "PATH": os.environ.get("PATH", os.defpath),
            "SystemRoot": os.environ.get("SystemRoot", ""),
            "HOME": str(tmp_path),
            "USERPROFILE": str(tmp_path),
            "DOCKER_CONFIG": str(tmp_path / "docker-config"),
            "CODEX_SKILLS_DIR": str(tmp_path / "skills"),
            "COMPOSE_DISABLE_ENV_FILE": "1",
        },
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    service = json.loads(result.stdout)["services"]["commander"]
    assert all(service["environment"][key] == "" for key in keys)
    assert service["environment"]["NOTION_CODER_TOKEN"] == "synthetic-coder"
    assert all(
        "automation" not in mount["target"].lower() for mount in service["volumes"]
    )
    assert service["cap_drop"] == ["ALL"]
    assert service.get("privileged", False) is False
    assert "no-new-privileges:true" in service["security_opt"]
