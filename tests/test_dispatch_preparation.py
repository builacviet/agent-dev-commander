"""Deterministic preparation and trusted approval checks use synthetic inputs only."""

from dataclasses import replace
from unittest.mock import Mock

import pytest
from commander.application.dispatch.evidence import ReadRefusal
from commander.application.dispatch.preflight import (
    AssignmentBinding,
    VerifiedAssignment,
)
from commander.application.dispatch.preparation import (
    ApprovalSnapshot,
    ApprovedIntent,
    RuntimeArtifacts,
    verify_approval,
)


@pytest.fixture
def approved():
    assignment = VerifiedAssignment(
        AssignmentBinding(
            "LEAN-01",
            "builacviet/agent-dev-commander",
            "a" * 40,
            "codex/lean-01",
            "/worktree",
            "model",
            "high",
            "false",
            "auto_review",
            "start",
            "b" * 64,
        )
    )
    snapshot = ApprovalSnapshot(
        "LEAN-01", "42ff9201-4abd-81ad-bfc7-d974cdb1d518", "c" * 64, "a" * 40
    )
    return assignment, snapshot


def test_approval_uses_independent_snapshot(approved):
    assignment, snapshot = approved
    reader = Mock()
    reader.current.return_value = True
    verify_approval(assignment, snapshot, reader)
    reader.current.assert_called_once_with(
        snapshot.task, snapshot.page, snapshot.revision
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("task", "OTHER"),
        ("base", "d" * 40),
        ("page", "bad"),
        ("revision", "bad"),
        ("revision", None),
    ],
)
def test_invalid_or_mismatched_snapshot_refuses_before_read(approved, field, value):
    assignment, snapshot = approved
    reader = Mock()
    with pytest.raises(ReadRefusal):
        verify_approval(assignment, replace(snapshot, **{field: value}), reader)
    reader.current.assert_not_called()


@pytest.mark.parametrize("result", [False, None, 1])
def test_stale_or_ambiguous_contract_refused(approved, result):
    assignment, snapshot = approved
    reader = Mock()
    reader.current.return_value = result
    with pytest.raises(ReadRefusal):
        verify_approval(assignment, snapshot, reader)


def test_real_notion_reader_compares_approved_digest(approved):
    import json

    from commander.infrastructure.ci_handoff import ReadResponse
    from commander.infrastructure.ci_handoff.notion import (
        ApprovedContractReader,
        contract_digest,
    )

    assignment, snapshot = approved
    heading = "Current Execution Contract — r1"
    blocks = [
        {
            "id": "42ff9201-4abd-8183-a243-c3692272c2eb",
            "type": "heading_2",
            "has_children": False,
            "heading_2": {"rich_text": [{"plain_text": heading}]},
        }
    ]
    page = {
        "id": snapshot.page,
        "archived": False,
        "in_trash": False,
        "properties": {
            "Task ID": {"rich_text": [{"plain_text": snapshot.task}]},
            "Owner Gate": {"select": {"name": "Approved"}},
            "Status": {"status": {"name": "In Progress"}},
        },
    }

    class Client:
        def read(self, resource, *, timeout, max_bytes):
            value = (
                page
                if resource.startswith("/v1/pages/")
                else {
                    "results": blocks,
                    "has_more": False,
                    "next_cursor": None,
                }
            )
            return ReadResponse(200, json.dumps(value).encode())

    reader = ApprovedContractReader(Client(), heading=heading, monotonic=lambda: 0)
    snapshot = replace(snapshot, revision=contract_digest(blocks))
    verify_approval(assignment, snapshot, reader)
    blocks[0]["heading_2"]["rich_text"][0]["plain_text"] = heading + " changed"
    with pytest.raises(ReadRefusal):
        verify_approval(assignment, snapshot, reader)


@pytest.fixture
def preparation(tmp_path, monkeypatch):
    import hashlib
    import json
    from types import SimpleNamespace

    from commander.application.dispatch.preflight import (
        StartAssignment,
        WorktreeRegistration,
    )
    from commander.application.dispatch.preparation import PreparationSettings
    from commander.composition import preparation_deps
    from commander.infrastructure.ci_handoff.notion import contract_digest
    from commander.infrastructure.ci_handoff.transport import HttpReply

    prompt = tmp_path / "prompt.txt"
    prompt.write_text("synthetic prompt", encoding="utf-8")
    binding = AssignmentBinding(
        "LEAN-01",
        "builacviet/agent-dev-commander",
        "a" * 40,
        "codex/lean-01",
        str(tmp_path),
        "model",
        "high",
        "false",
        "auto_review",
        "start",
        hashlib.sha256(prompt.read_bytes()).hexdigest(),
    )
    heading = "Current Execution Contract -- r1"
    blocks = [
        {
            "id": "42ff9201-4abd-8183-a243-c3692272c2eb",
            "type": "heading_2",
            "has_children": False,
            "heading_2": {"rich_text": [{"plain_text": heading}]},
        }
    ]
    intent = ApprovedIntent(
        binding.task,
        binding.repository,
        binding.base,
        binding.branch,
        binding.model,
        binding.effort,
        binding.network,
        binding.reviewer,
        binding.operation,
    )
    artifacts = RuntimeArtifacts(binding.worktree, binding.prompt_sha256)
    snapshot = ApprovalSnapshot(
        binding.task,
        "42ff9201-4abd-81ad-bfc7-d974cdb1d518",
        contract_digest(blocks),
        binding.base,
        intent,
    )
    settings = PreparationSettings(
        heading, "Status", 900, "11111111-1111-1111-1111-111111111111"
    )
    page = {
        "id": snapshot.page,
        "archived": False,
        "in_trash": False,
        "properties": {
            "Task ID": {"rich_text": [{"plain_text": binding.task}]},
            "Owner Gate": {"select": {"name": "Approved"}},
            "Status": {"status": {"name": "In Progress"}},
        },
    }
    root = "https://api.github.com/repos/" + binding.repository
    responses = {
        "https://api.notion.com/v1/pages/" + snapshot.page: page,
        "https://api.notion.com/v1/blocks/"
        + snapshot.page
        + "/children?page_size=100": {
            "results": blocks,
            "has_more": False,
            "next_cursor": None,
        },
        root: {
            "id": 2,
            "full_name": binding.repository,
            "owner": {"id": 1, "login": "builacviet"},
        },
        root + "/actions/workflows/ci.yml": {
            "id": 3,
            "path": ".github/workflows/ci.yml",
            "state": "active",
        },
        root + "/contents/.github/workflows/ci.yml?ref=" + binding.base: {
            "sha": "d" * 40,
            "path": ".github/workflows/ci.yml",
            "type": "file",
        },
    }
    calls = []

    def exchange(url, **kwargs):
        calls.append(url)
        assert kwargs.get("data") is None
        return HttpReply(200, json.dumps(responses[url]).encode())

    git = Mock()
    git.resolve.return_value = git.root.return_value = str(tmp_path)
    git.branch.return_value = binding.branch
    git.origin.return_value = "https://github.com/" + binding.repository + ".git"
    git.registration.return_value = WorktreeRegistration(True, True)
    git.dirty.return_value = False
    git.head.return_value = binding.base
    monkeypatch.setattr(preparation_deps, "GitWorktreeReader", lambda: git)
    identity = SimpleNamespace(repository=binding.repository, headers=dict)
    notion = SimpleNamespace(headers=dict)

    def factory(snap=snapshot, config=settings, runtime=artifacts):
        return preparation_deps.preparation_dependencies(
            snap,
            config,
            artifacts=runtime,
            github=identity,
            notion=notion,
            exchange=exchange,
            monotonic=lambda: 0,
        )

    request = StartAssignment(
        binding.task,
        binding.repository,
        binding.base,
        binding.branch,
        binding.worktree,
        binding.model,
        binding.effort,
        binding.network,
        str(prompt),
        "unused-json",
    )
    return SimpleNamespace(**locals())


def test_callable_composition_prepares_without_manual_metadata_or_authorization_json(
    preparation,
):
    from commander.composition.preparation_manifest import manifest_values

    r = preparation
    first = r.factory().execute(r.request)
    second = r.factory().execute(r.request)
    assert first == second
    assert first.authorization.approved is True
    assert first.authorization.binding == r.binding
    assert first.assignment == VerifiedAssignment(r.binding)
    values = manifest_values(first)
    assert values["github_account_id"] == 1
    assert values["github_repository_id"] == 2
    assert values["pins"]["workflow_id"] == 3
    assert values["pins"]["workflow_blob"] == "d" * 40
    assert values["pins"]["revision"] == r.snapshot.revision
    assert len(r.calls) == 10
    assert not (r.tmp_path / "unused-json").exists()


@pytest.mark.parametrize(
    "field,value",
    [
        ("branch", "codex/other"),
        ("base", "b" * 40),
        ("model", "other"),
        ("effort", "low"),
        ("network", "true"),
        ("repository", "other/repo"),
    ],
)
def test_preparation_reuses_exact_assignment_authority(preparation, field, value):
    r = preparation
    with pytest.raises(ReadRefusal):
        r.factory().execute(replace(r.request, **{field: value}))
    assert r.calls == []


@pytest.mark.parametrize("bad", [None, False, "true"])
def test_preparation_requires_trusted_approved_evidence(preparation, bad):
    r = preparation
    with pytest.raises(ReadRefusal):
        r.factory(replace(r.snapshot, approved_intent=bad)).execute(r.request)
    assert r.calls == []


def test_stale_approval_prevents_github_reads(preparation):
    r = preparation
    r.blocks[0]["heading_2"]["rich_text"][0]["plain_text"] += " changed"
    with pytest.raises(ReadRefusal):
        r.factory().execute(r.request)
    assert all("notion.com" in url for url in r.calls)


@pytest.mark.parametrize(
    "property,value",
    [
        ("Owner Gate", {"select": {"name": "Pending"}}),
        ("Status", {"status": {"name": "Done"}}),
        ("Task ID", {"rich_text": [{"plain_text": "OTHER"}]}),
    ],
)
def test_live_gate_and_task_must_still_match(preparation, property, value):
    r = preparation
    r.page["properties"][property] = value
    with pytest.raises(ReadRefusal):
        r.factory().execute(r.request)
    assert all("notion.com" in url for url in r.calls)


@pytest.mark.parametrize(
    "target,field,value",
    [
        ("repo", "full_name", "other/repo"),
        ("repo", "id", True),
        ("workflow", "state", "disabled_manually"),
        ("workflow", "id", None),
        ("blob", "sha", "bad"),
        ("blob", "type", "symlink"),
    ],
)
def test_bad_metadata_fails_closed(preparation, target, field, value):
    r = preparation
    urls = {
        "repo": r.root,
        "workflow": r.root + "/actions/workflows/ci.yml",
        "blob": r.root + "/contents/.github/workflows/ci.yml?ref=" + r.binding.base,
    }
    r.responses[urls[target]][field] = value
    with pytest.raises(ReadRefusal):
        r.factory().execute(r.request)


def test_provider_failure_is_sanitized(preparation):
    r = preparation
    from commander.infrastructure.ci_handoff.transport import HttpReply

    operation = r.factory()
    operation.metadata.client.exchange = lambda *a, **kw: HttpReply(503)
    with pytest.raises(ReadRefusal, match="evidence unavailable"):
        operation.execute(r.request)


def test_prompt_change_is_refused_before_provider_reads(preparation):
    r = preparation
    r.prompt.write_text("changed")
    with pytest.raises(ReadRefusal):
        r.factory().execute(r.request)
    assert r.calls == []


def test_prepared_manifest_uses_existing_launcher_validation(
    preparation, monkeypatch, tmp_path
):
    import json

    pytest.importorskip("fcntl", reason="Private POSIX manifest writer requires Linux")
    from commander.composition import ci_handoff_deps as module
    from commander.composition.preparation_manifest import manifest_values

    r = preparation
    prepared = r.factory().execute(r.request)
    # The private POSIX file primitive is separately exercised by hosted CI.
    validator = Mock(wraps=module.launcher)
    monkeypatch.setattr(module, "launcher", validator)
    target = tmp_path.parent / (tmp_path.name + "-manifest.json")
    module.write_manifest(prepared.assignment, manifest_values(prepared), str(target))
    validator.assert_called_once_with(str(target))
    assert json.loads(target.read_text())["assignment"]["task"] == "LEAN-01"
    with pytest.raises(ReadRefusal):
        module.write_manifest(
            prepared.assignment, manifest_values(prepared), str(target)
        )
    assert target.exists()
    target.unlink()


def test_manifest_validation_failure_removes_only_new_file(
    preparation, monkeypatch, tmp_path
):
    pytest.importorskip("fcntl", reason="Private POSIX manifest writer requires Linux")
    from commander.composition import ci_handoff_deps as module
    from commander.composition.preparation_manifest import manifest_values

    r = preparation
    prepared = r.factory().execute(r.request)
    monkeypatch.setattr(module, "launcher", Mock(side_effect=ReadRefusal("invalid")))
    target = tmp_path.parent / (tmp_path.name + "-invalid.json")
    with pytest.raises(ReadRefusal):
        module.write_manifest(
            prepared.assignment, manifest_values(prepared), str(target)
        )
    assert not target.exists()


@pytest.mark.parametrize(
    "resource",
    [
        "/repos/other/repo",
        "/repos/builacviet/agent-dev-commander/issues",
        "/repos/builacviet/agent-dev-commander/contents/.github/workflows/ci.yml?ref=main",
        "https://foreign.invalid/repos/builacviet/agent-dev-commander",
    ],
)
def test_preparation_transport_refuses_unapproved_resources(preparation, resource):
    from commander.application.ci_handoff.evidence import EvidenceUnavailable

    r = preparation
    with pytest.raises(EvidenceUnavailable):
        r.factory().metadata.client.read(resource, timeout=15, max_bytes=1024)
    assert r.calls == []


def test_resume_preparation_preserves_exact_session_and_prior_binding(preparation):
    from commander.application.dispatch.preflight import ResumeAssignment

    r = preparation
    session = "11111111-1111-1111-1111-111111111111"
    approved = VerifiedAssignment(
        replace(r.binding, operation="resume"), session, "run-000001"
    )
    snapshot = replace(
        r.snapshot,
        approved_intent=replace(
            r.intent, operation="resume", session=session, prior_invocation="run-000001"
        ),
    )
    request = ResumeAssignment(**vars(r.request), session=session)
    r.git.dirty.return_value = True
    r.git.head.return_value = "b" * 40
    result = r.factory(snapshot).execute(request)
    assert result.assignment == approved
    assert result.authorization.session == session
    assert result.authorization.prior_invocation == "run-000001"
    r.calls.clear()
    with pytest.raises(ReadRefusal):
        r.factory(snapshot).execute(
            replace(request, session="22222222-2222-2222-2222-222222222222")
        )
    assert r.calls == []


def test_start_preparation_keeps_clean_exact_head_gate(preparation):
    r = preparation
    r.git.head.return_value = "b" * 40
    with pytest.raises(ReadRefusal, match="exact base HEAD"):
        r.factory().execute(r.request)
    assert r.calls == []
    r.git.head.return_value = r.binding.base
    r.git.dirty.return_value = True
    with pytest.raises(ReadRefusal, match="clean worktree"):
        r.factory().execute(r.request)
    assert r.calls == []


@pytest.mark.parametrize("resume", [False, True])
def test_preparation_does_not_bypass_execution_duplicate_guards(preparation, resume):
    from contextlib import contextmanager

    from commander.application.dispatch.execution import (
        ExecutionResources,
        ResumeUseCase,
        StartUseCase,
    )
    from commander.application.dispatch.preflight import ResumeAssignment

    r = preparation
    snapshot, request = r.snapshot, r.request
    if resume:
        session = "11111111-1111-1111-1111-111111111111"
        snapshot = replace(
            snapshot,
            approved_intent=replace(
                r.intent,
                operation="resume",
                session=session,
                prior_invocation="run-000001",
            ),
        )
        request = ResumeAssignment(**vars(request), session=session)
    operation = r.factory(snapshot)
    prepared = operation.execute(request)
    store, runner, post_exit = Mock(), Mock(), Mock()
    store.history.return_value = ("run-000001", "run-000002")

    @contextmanager
    def acquire(assignment):
        assert assignment == prepared.assignment
        yield ExecutionResources(store, runner)

    scope = Mock()
    scope.acquire.side_effect = acquire
    use_case = ResumeUseCase if resume else StartUseCase
    with pytest.raises(
        ReadRefusal, match="already consumed" if resume else "already has invocation"
    ):
        use_case(operation.preflight, scope, post_exit).execute(request)
    store.create.assert_not_called()
    runner.run.assert_not_called()
    post_exit.execute.assert_not_called()


def test_runtime_artifacts_generated_after_approval(preparation):
    import hashlib

    r = preparation
    r.prompt.write_text("generated after approval")
    runtime = replace(
        r.artifacts, prompt_sha256=hashlib.sha256(r.prompt.read_bytes()).hexdigest()
    )
    result = r.factory(runtime=runtime).execute(r.request)
    assert result.assignment.binding.prompt_sha256 == runtime.prompt_sha256
    assert r.snapshot.approved_intent == r.intent


def test_one_command_wires_real_lean01_preparation(preparation, monkeypatch):
    pytest.importorskip("fcntl", reason="Existing manifest wiring requires Linux")
    from pathlib import Path

    from commander.application.dispatch.one_command import (
        MaterializedStart,
        StartupSummary,
    )
    from commander.composition import one_command_deps as module
    from commander.composition.preparation_deps import preparation_dependencies
    from scripts.one_command_dispatch import publish_manifest

    r = preparation
    workspace, runner = Mock(), Mock()
    workspace.create.return_value = MaterializedStart(
        r.request, r.artifacts, "private-manifest"
    )
    runner.start.return_value = StartupSummary(r.intent.task, "starting")
    monkeypatch.setattr(module, "GitStartWorkspace", lambda *args: workspace)
    monkeypatch.setattr(module, "LegacyStartupLauncher", lambda *args: runner)
    operation = module.one_command_dependencies(
        r.snapshot,
        r.settings,
        checkout=Path("repo"),
        worktree=Path(r.binding.worktree),
        artifacts=Path("private"),
        github=r.identity,
        notion=r.notion,
        exchange=r.exchange,
        preparation_factory=preparation_dependencies,
        publish_manifest=publish_manifest,
    )
    operation.publish_manifest = Mock()
    assert operation.execute(r.snapshot, r.settings).status == "starting"
    prepared = operation.publish_manifest.call_args.args[0]
    assert prepared.assignment.binding == r.binding
    assert prepared.pins.revision == r.snapshot.revision
    assert prepared.metadata.workflow_blob == "d" * 40
    runner.start.assert_called_once_with(
        workspace.create.return_value, prepared.assignment
    )
