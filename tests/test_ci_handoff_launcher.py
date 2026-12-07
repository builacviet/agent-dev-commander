"""Offline explicit operator launcher and completed registry binding tests."""

import json
from dataclasses import asdict
from pathlib import Path
from unittest.mock import Mock

import pytest
from commander.application.ci_handoff.evidence import EvidenceUnavailable
from commander.application.dispatch.evidence import ReadRefusal
from commander.composition import ci_handoff_deps as module
from commander.infrastructure.ci_handoff.registry import RegistryReader
from commander.infrastructure.dispatch.execution import authority_record
from test_ci_handoff_integration import integrated as integrated  # noqa: PLC0414
from test_ci_handoff_reader import setup as setup  # noqa: PLC0414


def test_default_disabled():
    assert module.launcher(None) is None


@pytest.fixture
def manifest(integrated, tmp_path):
    r = integrated
    path = tmp_path / "authorization.json"
    path.write_text(
        json.dumps(
            {
                "assignment": authority_record(r.assignment),
                "pins": asdict(r.pins),
                "github_account_id": 1,
                "github_repository_id": 2,
                "approved_blocks": [],
                "trusted_log_hosts": [],
            }
        )
    )
    path.chmod(0o600)
    return path


def test_invalid_manifest(manifest):
    manifest.chmod(0o644)
    with pytest.raises(ReadRefusal):
        module.launcher(str(manifest))


def test_completed_registry(integrated):
    r = integrated
    observed = RegistryReader(Path(r.result.log_directory).parents[1]).completed(
        r.assignment, r.result
    )
    assert observed.binding == r.s.binding
    assert observed.head == r.s.request.head


def test_assignment_mismatch_before_provider(integrated, manifest, monkeypatch):
    auth = Mock()
    monkeypatch.setattr(module, "authenticate_github", auth)
    data = json.loads(manifest.read_text())
    data["assignment"]["branch"] = "wrong"
    manifest.write_text(json.dumps(data))
    hook = module.launcher(str(manifest))
    with pytest.raises(EvidenceUnavailable, match="assignment mismatch"):
        hook.execute(integrated.assignment, integrated.result)
    auth.assert_not_called()


def test_operator_snapshot_and_provider_wiring(integrated, manifest, monkeypatch):
    r = integrated
    hook = module.launcher(str(manifest))
    manifest.write_text("{}")
    reader = Mock()
    reader.return_value.completed.return_value = RegistryReader(
        Path(r.result.log_directory).parents[1]
    ).completed(r.assignment, r.result)
    monkeypatch.setattr(module, "RegistryReader", reader)
    for key, value in {
        "GITHUB_AUTOMATION_APP_ID": "123",
        "GITHUB_AUTOMATION_INSTALLATION_ID": "456",
        "GITHUB_AUTOMATION_PEM_PATH": "/run/secrets/github-automation-app.pem",
        "NOTION_AUTOMATION_TOKEN": "synthetic",
    }.items():
        monkeypatch.setenv(key, value)
    github = Mock(return_value=r.inputs.github)
    notion = Mock(return_value=r.inputs.notion)
    monkeypatch.setattr(module, "authenticate_github", github)
    monkeypatch.setattr(module, "authenticate_notion", notion)
    inputs = hook.inputs(r.assignment, r.result)
    assert inputs.opt_in.binding == r.s.binding
    assert inputs.opt_in.head == r.s.request.head
    assert github.call_count == notion.call_count == 1
