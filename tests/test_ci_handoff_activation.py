"""Synthetic Compose configuration checks; no engine, stack or real secrets."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(
    shutil.which("docker") is None,
    reason="Docker Compose CLI unavailable locally",
)
def test_compose_loads_automation_settings_from_env_files(tmp_path):
    # Render Compose using isolated synthetic credential files.
    shutil.copyfile(ROOT / "compose.yaml", tmp_path / "compose.yaml")

    github_settings = {
        "GITHUB_AUTOMATION_APP_ID": "123456",
        "GITHUB_AUTOMATION_INSTALLATION_ID": "654321",
        "GITHUB_AUTOMATION_PEM_PATH": "/synthetic/github.pem",
    }

    notion_settings = {
        "NOTION_AUTOMATION_TOKEN": "synthetic-automation-token",
        "NOTION_CODER_TOKEN": "synthetic-coder",
    }

    for provider, settings in (
        ("github", github_settings),
        ("notion", notion_settings),
    ):
        directory = tmp_path / "credentials" / provider
        directory.mkdir(parents=True)

        (directory / f"{provider}.env").write_text(
            "\n".join(
                f"{key}={value}" for key, value in settings.items()
            ) + "\n",
            encoding="utf-8",
        )

    config = tmp_path / "docker-config"
    config.mkdir()

    binary = Path(shutil.which("docker")).resolve()
    (config / "config.json").write_text(
        json.dumps(
            {
                "cliPluginsExtraDirs": [
                    str(binary.parent.parent / "cli-plugins")
                ],
            }
        ),
        encoding="utf-8",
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
            "DOCKER_CONFIG": str(config),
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
    environment = service["environment"]

    expected = {**github_settings, **notion_settings}

    for key, value in expected.items():
        assert environment.get(key) == value, (
            f"Unexpected Compose environment value for {key}"
        )
