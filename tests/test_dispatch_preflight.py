from dataclasses import replace

import pytest

from commander.application.dispatch.evidence import ReadRefusal
from commander.application.dispatch.preflight import (
    AssignmentBinding,
    AssignmentPreflight,
    AuthorizationEvidence,
    ResumeAssignment,
    StartAssignment,
    WorktreeRegistration,
)
from commander.infrastructure.dispatch.assignment_reader import FileAuthorizationReader
from commander.interfaces.cli.assignment import assignment_response

BASE = "a" * 40
SESSION = "11111111-1111-1111-1111-111111111111"
REQUEST = StartAssignment(
    "TASK",
    "test/repo",
    BASE,
    "codex/task",
    "work-ref",
    "model",
    "medium",
    "false",
    "prompt-ref",
    "auth-ref",
)
BINDING = AssignmentBinding(
    "TASK",
    "test/repo",
    BASE,
    "codex/task",
    "/resolved",
    "model",
    "medium",
    "false",
    "auto_review",
    "start",
    "digest",
)


class Evidence:
    """Semantic fake: track observations and prohibit reads past a failure."""

    def __init__(self, **overrides):
        self.calls = []
        self.values = {
            "resolve": "/resolved",
            "root": "/resolved",
            "branch": "codex/task",
            "origin": "https://github.com/test/repo.git",
            "registration": WorktreeRegistration(True, True),
            "dirty": False,
            "head": BASE,
            "require_ancestor": None,
            "read": AuthorizationEvidence(True, BINDING, None, None),
            "prompt_digest": "digest",
            **overrides,
        }

    def __getattr__(self, name):
        def read(*args):
            self.calls.append(name)
            value = self.values[name]
            if isinstance(value, Exception):
                raise value
            return value

        return read


def test_start_order_and_legacy_serialization():
    evidence = Evidence()
    result = AssignmentPreflight(evidence, evidence).execute(REQUEST)
    assert evidence.calls == [
        "resolve",
        "root",
        "branch",
        "origin",
        "registration",
        "dirty",
        "head",
        "require_ancestor",
        "read",
        "prompt_digest",
    ]
    work, authority = assignment_response(result)
    assert str(work) == "/resolved"
    assert authority == {
        "task": "TASK",
        "repository": "test/repo",
        "base": BASE,
        "branch": "codex/task",
        "worktree": "/resolved",
        "model": "model",
        "effort": "medium",
        "network": "false",
        "reviewer": "auto_review",
        "operation": "start",
        "prompt_sha256": "digest",
    }


def test_resume_skips_start_only_checks_and_preserves_prior_binding():
    evidence = Evidence(
        dirty=AssertionError("resume must allow dirty"),
        head=AssertionError("resume must allow descendant HEAD"),
        read=AuthorizationEvidence(
            True, replace(BINDING, operation="resume"), SESSION, "run-000123"
        ),
    )
    request = ResumeAssignment(**REQUEST.__dict__, session=SESSION)
    result = AssignmentPreflight(evidence, evidence).execute(request)
    _, authority = assignment_response(result)
    assert authority["session"] == SESSION
    assert authority["prior_invocation"] == "run-000123"
    assert "dirty" not in evidence.calls and "head" not in evidence.calls


@pytest.mark.parametrize(
    "assignment",
    [
        None,
        {},
        replace(REQUEST, task=None),
        replace(REQUEST, task="!", base="!"),
        replace(REQUEST, base="!", repository="!"),
        replace(REQUEST, repository="!", branch="!"),
        replace(REQUEST, branch="!"),
        replace(REQUEST, network="invalid"),
    ],
)
def test_invalid_direct_input_never_reads_evidence(assignment):
    evidence = Evidence()
    with pytest.raises(ReadRefusal):
        AssignmentPreflight(evidence, evidence).execute(assignment)
    assert evidence.calls == []


@pytest.mark.parametrize(
    "name,value,message",
    [
        ("root", "/other", "Worktree mismatch"),
        ("branch", "codex/other", "Branch mismatch"),
        ("origin", "https://github.com/other/repo", "Repository mismatch"),
        (
            "registration",
            WorktreeRegistration(False, False),
            "Dedicated worktree not registered",
        ),
        (
            "registration",
            WorktreeRegistration(True, False),
            "Dedicated worktree required",
        ),
        ("dirty", True, "Start requires a clean worktree"),
        ("head", "b" * 40, "Start requires exact base HEAD"),
        (
            "require_ancestor",
            ReadRefusal("Git verification failed"),
            "Git verification failed",
        ),
        ("read", ReadRefusal("Invalid record"), "Invalid record"),
        ("prompt_digest", OSError("missing prompt"), "missing prompt"),
    ],
)
def test_first_failed_evidence_stops_following_observations(name, value, message):
    evidence = Evidence(**{name: value})
    with pytest.raises((ReadRefusal, OSError), match=message):
        AssignmentPreflight(evidence, evidence).execute(REQUEST)
    assert evidence.calls[-1] == name
    if name not in ("read", "prompt_digest"):
        assert "read" not in evidence.calls


@pytest.mark.parametrize(
    "changes,message",
    [
        ({"approved": False}, "Authorization record does not match invocation"),
        ({"binding": None}, "Authorization record does not match invocation"),
        (
            {"binding": replace(BINDING, reviewer="other")},
            "Authorization record does not match invocation",
        ),
        (
            {"binding": replace(BINDING, prompt_sha256="other")},
            "Authorization record does not match invocation",
        ),
    ],
)
def test_mismatched_authority_refuses_after_digest(changes, message):
    evidence = Evidence(
        read=replace(AuthorizationEvidence(True, BINDING, None, None), **changes)
    )
    with pytest.raises(ReadRefusal, match=message):
        AssignmentPreflight(evidence, evidence).execute(REQUEST)
    assert evidence.calls[-1] == "prompt_digest"


@pytest.mark.parametrize(
    "content,message",
    [
        ("null", "Invalid record"),
        ("[]", "Invalid record"),
        ("{", "Missing or invalid record"),
    ],
)
def test_record_adapter_shape_failure(tmp_path, content, message):
    path = tmp_path / "record"
    path.write_text(content)
    with pytest.raises(ReadRefusal, match=message):
        FileAuthorizationReader().read(str(path))


@pytest.mark.parametrize("value", [None, 1, True, [], {}, "wrong"])
def test_record_field_normalization_defers_mismatch_until_policy(tmp_path, value):
    import json
    from dataclasses import asdict

    record = {**asdict(BINDING), "approved": True, "model": value}
    path = tmp_path / "record"
    path.write_text(json.dumps(record))
    result = FileAuthorizationReader().read(str(path))
    assert result.approved is True
    if isinstance(value, str):
        assert result.binding.model == value
    else:
        assert result.binding is None
