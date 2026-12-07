"""Synthetic approved inputs and fake runner; never dispatch a live Coder."""

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from commander.application.dispatch.evidence import ReadRefusal
from commander.application.dispatch.one_command import (
    MaterializedStart,
    OneCommandDispatch,
    StartupSummary,
)
from commander.application.dispatch.preflight import StartAssignment, VerifiedAssignment
from commander.application.dispatch.preparation import (
    ApprovalSnapshot,
    ApprovedIntent,
    PreparationSettings,
    RuntimeArtifacts,
    bind_runtime,
)
from commander.infrastructure.dispatch import one_command as infrastructure
from commander.infrastructure.dispatch.one_command import (
    GitStartWorkspace,
    LegacyStartupLauncher,
)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    # Fake only the POSIX private-file I/O on Windows; never relax production flags.
    if infrastructure.os.name == "nt":

        def fake_private_write(path, value):
            with path.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(value)

        monkeypatch.setattr(infrastructure, "private_write", fake_private_write)
    intent = ApprovedIntent(
        "LEAN-02",
        "builacviet/agent-dev-commander",
        "a" * 40,
        "codex/lean-02",
        "model",
        "medium",
        "false",
        "auto_review",
        "start",
    )
    snapshot = ApprovalSnapshot(
        "LEAN-02", "42ff9201-4abd-81fd-a1d7-fd1ef50ac9dd", "b" * 64, intent.base, intent
    )
    settings = PreparationSettings(
        "Current Execution Contract -- r1",
        "Status",
        900,
        "11111111-1111-1111-1111-111111111111",
    )
    artifacts = RuntimeArtifacts(str(tmp_path / "worktree"), "c" * 64)
    assignment = VerifiedAssignment(bind_runtime(intent, artifacts).binding)
    request = StartAssignment(
        intent.task,
        intent.repository,
        intent.base,
        intent.branch,
        artifacts.worktree,
        intent.model,
        intent.effort,
        intent.network,
        str(tmp_path / "prompt.txt"),
        str(tmp_path / "authorization.json"),
    )
    materialized = MaterializedStart(
        request, artifacts, str(tmp_path / "manifest.json")
    )
    approval, workspace, prepare, publish, launcher = (Mock() for _ in range(5))
    approval.current.return_value = True
    workspace.create.return_value = materialized
    prepare.return_value.execute.return_value = SimpleNamespace(assignment=assignment)
    launcher.start.return_value = StartupSummary(intent.task, "running", "run-000001")
    operation = OneCommandDispatch(approval, workspace, prepare, publish, launcher)
    return SimpleNamespace(**locals())


def test_start_reuses_preparation_and_preserves_runtime_binding(setup):
    r = setup
    assert r.operation.execute(r.snapshot, r.settings) == r.launcher.start.return_value
    r.prepare.assert_called_once_with(r.snapshot, r.settings, r.artifacts)
    r.prepare.return_value.execute.assert_called_once_with(r.request)
    r.publish.assert_called_once_with(
        r.prepare.return_value.execute.return_value, r.materialized.manifest
    )
    r.launcher.start.assert_called_once_with(r.materialized, r.assignment)
    assert r.approval.current.call_count == 2


@pytest.mark.parametrize(
    "change", ["stale", "base", "task", "resume", "intent", "revision"]
)
def test_refuses_unapproved_input_before_effects(setup, change):
    r = setup
    snapshot = r.snapshot
    if change == "stale":
        r.approval.current.return_value = False
    elif change in ("task", "base", "revision"):
        snapshot = replace(snapshot, **{change: "mismatch"})
    elif change == "resume":
        snapshot = replace(
            snapshot, approved_intent=replace(r.intent, operation="resume")
        )
    else:
        snapshot = replace(snapshot, approved_intent=None)
    result = r.operation.execute(snapshot, r.settings)
    assert result.status == "refused"
    r.workspace.create.assert_not_called()
    r.launcher.start.assert_not_called()


def test_approval_changed_during_preparation_prevents_launch(setup):
    r = setup
    r.approval.current.side_effect = [True, False]
    assert r.operation.execute(r.snapshot, r.settings).status == "refused"
    r.launcher.start.assert_not_called()


@pytest.mark.parametrize("stage", ["workspace", "prepare", "publish", "launcher"])
def test_duplicate_mismatch_and_launch_failures_are_sanitized(setup, stage):
    r = setup
    target = {
        "workspace": r.workspace.create,
        "prepare": r.prepare.return_value.execute,
        "publish": r.publish,
        "launcher": r.launcher.start,
    }[stage]
    target.side_effect = ReadRefusal("secret-provider-content")
    result = r.operation.execute(r.snapshot, r.settings)
    assert result.status == "refused"
    assert "secret" not in result.error
    if stage != "launcher":
        r.launcher.start.assert_not_called()


@pytest.fixture
def git_workspace(setup, monkeypatch):
    r = setup
    checkout = r.tmp_path / "checkout"
    checkout.mkdir()
    calls = []

    def git(root, *args):
        calls.append(args)
        if args[0] == "remote":
            return "https://github.com/" + r.intent.repository + ".git"
        if args[0] == "rev-parse":
            return r.intent.base
        if args[0] == "show":
            assert args[1] == r.intent.base + ":templates/dispatch/start-v1.txt"
            return "Approved $page $contract"
        if args[0] == "worktree":
            Path(args[-2]).mkdir()
        return ""

    monkeypatch.setattr(infrastructure, "_git", git)
    workspace = GitStartWorkspace(
        checkout, r.tmp_path / "fresh", r.tmp_path / "private"
    )
    return SimpleNamespace(**locals())


def test_worktree_exact_base_and_template_from_commit_only(git_workspace):
    r = git_workspace
    (r.checkout / "templates").mkdir()
    (r.checkout / "templates/start-v1.txt").write_text("MUTABLE MALICIOUS TEMPLATE")
    first = r.workspace.create(r.r.snapshot)
    prompt = Path(first.request.prompt).read_text()
    assert "MUTABLE" not in prompt
    assert r.r.snapshot.revision in prompt
    assert (
        "worktree",
        "add",
        "-b",
        r.r.intent.branch,
        str(r.workspace.worktree),
        r.r.intent.base,
    ) in r.calls
    assert (
        first.artifacts.prompt_sha256
        == infrastructure.hashlib.sha256(prompt.encode()).hexdigest()
    )
    with pytest.raises(ReadRefusal):
        r.workspace.create(r.r.snapshot)
    assert Path(first.request.prompt).read_text() == prompt


@pytest.mark.parametrize("destination", ["worktree", "artifacts"])
def test_never_overwrites_existing_data(git_workspace, destination):
    r = git_workspace
    target = getattr(r.workspace, destination)
    target.mkdir()
    (target / "data").write_text("keep")
    with pytest.raises(ReadRefusal):
        r.workspace.create(r.r.snapshot)
    assert (target / "data").read_text() == "keep"
    assert not r.calls


def test_repository_mismatch_or_missing_base_template_prevents_git_effects(
    git_workspace, monkeypatch
):
    r = git_workspace
    monkeypatch.setattr(infrastructure, "_git", Mock(return_value="other/repo"))
    with pytest.raises(ReadRefusal):
        r.workspace.create(r.r.snapshot)
    assert not r.workspace.worktree.exists()


@pytest.mark.parametrize(
    "observed,exit_code,expected",
    [
        ("running", None, "running"),
        (None, None, "starting"),
        ("starting", None, "starting"),
        (None, 1, "stopped"),
    ],
)
def test_bounded_startup_never_infers_running_from_spawn(
    setup, observed, exit_code, expected
):
    r = setup
    process = Mock()
    process.poll.return_value = exit_code
    spawn = Mock(return_value=process)
    observe = Mock(
        return_value=StartupSummary(r.intent.task, observed, "run-000001")
        if observed
        else None
    )
    ticks = iter([0, 0, 2])
    launcher = LegacyStartupLauncher(
        Path("legacy.py"),
        r.tmp_path,
        spawn=spawn,
        clock=lambda: next(ticks),
        sleep=Mock(),
        observe=observe,
    )
    result = launcher.start(r.materialized, r.assignment)
    assert result.status == expected
    if expected == "starting" and observed is None:
        assert result.invocation is None
    args = spawn.call_args.args[0]
    assert args[2] == "start"
    assert "--automation-authorization" in args
    assert process.wait.call_count == 0
    authority = json.loads(Path(r.request.authorization).read_text())
    assert authority["approved"] is True
    assert authority["prompt_sha256"] == r.artifacts.prompt_sha256


def test_spawn_error_is_sanitized_by_usecase(setup):
    r = setup
    r.operation.launcher = LegacyStartupLauncher(
        Path("legacy.py"), r.tmp_path, spawn=Mock(side_effect=OSError("token"))
    )
    result = r.operation.execute(r.snapshot, r.settings)
    assert result.status == "refused"
    assert "token" not in result.error


def test_cli_outputs_single_sanitized_summary_on_unsupported_os(capsys, monkeypatch):
    from scripts import one_command_dispatch as cli

    monkeypatch.setattr(cli.sys, "platform", "win32")
    assert (
        cli.main(
            [
                "--approved-snapshot",
                "private.json",
                "--settings",
                "settings.json",
                "--checkout",
                "repo",
                "--worktree",
                "worktree",
                "--artifacts",
                "private",
            ]
        )
        == 1
    )
    output = capsys.readouterr()
    assert json.loads(output.out)["status"] == "refused"
    assert not output.err


def test_existing_cli_remains_available():
    pytest.importorskip(
        "fcntl", reason="Legacy CLI retains its Linux execution dependency"
    )
    from scripts import codex_dispatch

    assert callable(codex_dispatch.main)


@pytest.mark.parametrize(
    "field,value",
    [
        ("network", "yes"),
        ("model", "-bad"),
        ("effort", "invalid"),
        ("branch", "main"),
        ("reviewer", "never"),
        ("model", None),
    ],
)
def test_invalid_intent_cannot_create_workspace(setup, field, value):
    r = setup
    snapshot = replace(r.snapshot, approved_intent=replace(r.intent, **{field: value}))
    assert r.operation.execute(snapshot, r.settings).status == "refused"
    r.workspace.create.assert_not_called()


def test_private_file_primitives_are_exclusive_and_owner_only(tmp_path):
    import os
    import stat

    if os.name != "posix":
        pytest.skip("POSIX private-file permissions require Linux")
    target = tmp_path / "private.json"
    infrastructure.private_write(target, '{"approved": true}')
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert infrastructure.private_json(str(target)) == {"approved": True}
    with pytest.raises(FileExistsError):
        infrastructure.private_write(target, "overwrite")
    target.chmod(0o644)
    with pytest.raises(ReadRefusal):
        infrastructure.private_json(str(target))
    link = tmp_path / "link.json"
    link.symlink_to(target)
    with pytest.raises(ReadRefusal):
        infrastructure.private_json(str(link))


def test_registry_observation_requires_exact_binding_and_live_evidence(
    setup, monkeypatch
):
    import sys
    from dataclasses import asdict

    from commander.application.dispatch.evidence import InvocationEvidence, TaskEvidence

    r = setup
    (r.tmp_path / r.intent.task).mkdir()
    reader = Mock()
    evidence = InvocationEvidence(
        "run-000001", "model", "medium", None, (), False, live=False
    )
    reader.read_task.return_value = TaskEvidence("private", (evidence,))
    reader.legacy_records = {"run-000001": {"metadata": asdict(r.assignment.binding)}}
    monkeypatch.setitem(
        sys.modules,
        "commander.infrastructure.dispatch.invocation_reader",
        SimpleNamespace(FileInvocationReader=lambda root: reader),
    )
    launcher = LegacyStartupLauncher(Path("legacy.py"), r.tmp_path)
    assert launcher._observe(r.assignment).status == "starting"
    reader.read_task.return_value = TaskEvidence(
        "private", (replace(evidence, live=True),)
    )
    assert launcher._observe(r.assignment).status == "running"
    reader.legacy_records["run-000001"]["metadata"]["base"] = "d" * 40
    with pytest.raises(ReadRefusal, match="binding mismatch"):
        launcher._observe(r.assignment)


def test_deterministic_render_ignores_destination_paths(git_workspace):
    r = git_workspace
    first = r.workspace.create(r.r.snapshot)
    second = GitStartWorkspace(
        r.checkout, r.r.tmp_path / "second-worktree", r.r.tmp_path / "second-private"
    ).create(r.r.snapshot)
    assert (
        Path(first.request.prompt).read_bytes()
        == Path(second.request.prompt).read_bytes()
    )
    assert first.artifacts.prompt_sha256 == second.artifacts.prompt_sha256


@pytest.mark.parametrize("failure", ["base", "template", "branch"])
def test_git_mismatch_and_existing_branch_do_not_launch_or_cleanup(
    git_workspace, monkeypatch, failure
):
    r = git_workspace
    git = infrastructure._git

    def fail(root, *args):
        if failure == "base" and args[0] == "rev-parse":
            return "d" * 40
        if (failure == "template" and args[0] == "show") or (
            failure == "branch" and args[0] == "worktree"
        ):
            raise ReadRefusal("Git verification failed")
        return git(root, *args)

    monkeypatch.setattr(infrastructure, "_git", fail)
    with pytest.raises(ReadRefusal):
        r.workspace.create(r.r.snapshot)
    assert not r.workspace.artifacts.exists()
    assert not r.workspace.worktree.exists()


@pytest.mark.parametrize("bad", [None, [], "bad", 1])
def test_malformed_operator_settings_fail_closed_before_authentication(
    setup, monkeypatch, bad
):
    from dataclasses import asdict

    r = setup
    snapshot = asdict(r.snapshot)
    snapshot["approved_blocks"] = []
    monkeypatch.setattr(
        infrastructure,
        "private_json",
        Mock(
            side_effect=[
                snapshot,
                {
                    "preparation": bad,
                    "github_identity": {"account_id": 1, "repository_id": 2},
                },
            ]
        ),
    )
    from commander.application.ci_handoff.evidence import EvidenceUnavailable

    with pytest.raises((ReadRefusal, EvidenceUnavailable, TypeError)):
        infrastructure.read_operator_inputs("snapshot", "settings")


def test_operator_inputs_keep_independent_snapshot_without_manual_runtime_fields(
    setup, monkeypatch
):
    from dataclasses import asdict

    r = setup
    snapshot, settings = asdict(r.snapshot), asdict(r.settings)
    snapshot["approved_blocks"] = []
    settings["trusted_log_hosts"] = []
    monkeypatch.setattr(
        infrastructure,
        "private_json",
        Mock(
            side_effect=[
                snapshot,
                {
                    "preparation": settings,
                    "github_identity": {"account_id": 1, "repository_id": 2},
                },
            ]
        ),
    )
    inputs = infrastructure.read_operator_inputs("snapshot", "settings")
    assert inputs.snapshot == r.snapshot
    assert inputs.settings == r.settings
    assert inputs.repository_id == 2
