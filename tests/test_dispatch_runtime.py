"""Semantic worktree queries translate concrete Git results at the adapter boundary."""

import subprocess
from pathlib import Path

import pytest

from commander.application.dispatch_contracts import Refusal, WorktreeRegistration
from commander.infrastructure import dispatch_runtime
from commander.infrastructure.dispatch_runtime import DispatchRuntime

WORKTREE = Path("/dedicated task")
BASE = "a" * 40


@pytest.mark.parametrize(
    "method,arguments,keywords,output,expected,command",
    [
        (
            "checkout_root",
            (),
            {},
            str(WORKTREE) + "\n",
            str(WORKTREE),
            ["rev-parse", "--show-toplevel"],
        ),
        (
            "checkout_branch",
            (),
            {},
            "codex/task\n",
            "codex/task",
            ["branch", "--show-current"],
        ),
        (
            "matches_repository",
            ("test/repo",),
            {},
            "https://github.com/test/repo.git\n",
            True,
            ["remote", "get-url", "origin"],
        ),
        (
            "registration",
            ("codex/task",),
            {},
            "worktree /main\nbranch refs/heads/main\n\nworktree /dedicated task\nbranch refs/heads/codex/task\n",
            WorktreeRegistration(True, True),
            ["worktree", "list", "--porcelain"],
        ),
        ("has_changes", (), {}, "?? new\n", True, ["status", "--porcelain"]),
        (
            "has_changes",
            (),
            {"all_untracked": True},
            "",
            False,
            ["status", "--porcelain", "--untracked-files=all"],
        ),
        ("head", (), {}, BASE + "\n", BASE, ["rev-parse", "HEAD"]),
        (
            "verify_ancestry",
            (BASE,),
            {},
            "",
            None,
            ["merge-base", "--is-ancestor", BASE, "HEAD"],
        ),
    ],
)
def test_worktree_query_translation_and_failure_semantics(
    monkeypatch, method, arguments, keywords, output, expected, command
):
    calls = []
    returncode = 0

    def run(argv, **kwargs):
        calls.append(argv)
        assert kwargs == {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.DEVNULL,
            "text": True,
            "check": False,
        }
        return subprocess.CompletedProcess(argv, returncode, stdout=output)

    monkeypatch.setattr(dispatch_runtime.subprocess, "run", run)
    query = getattr(DispatchRuntime(), method)
    assert query(WORKTREE, *arguments, **keywords) == expected
    assert calls == [["git", "-C", str(WORKTREE), *command]]
    returncode = 1
    with pytest.raises(Refusal, match="^Git verification failed$"):
        query(WORKTREE, *arguments, **keywords)


@pytest.mark.parametrize(
    "repository,remote,expected",
    [
        ("test/repo", "https://github.com/test/repo.git", True),
        ("test/repo", "https://github.com/test/repo", True),
        ("test/repo", "git@github.com:test/repo.git", True),
        ("test/repo.git", "https://github.com/test/repo.git", True),
        ("test/repo.git", "https://github.com/test/repo.git.git", True),
        ("test/repo", "https://github.com/test/repo/", False),
        ("test/repo", "ssh://git@github.com/test/repo.git", False),
        ("test/repo", "git@github.com:test/repo", False),
        ("test/repo", "https://github.com/other/repo.git", False),
        ("test/repo", "https://github.example/test/repo.git", False),
        ("test/repo", "", False),
    ],
)
def test_repository_spellings_remain_exact(monkeypatch, repository, remote, expected):
    monkeypatch.setattr(dispatch_runtime, "git", lambda *args: remote)
    assert DispatchRuntime().matches_repository(WORKTREE, repository) is expected


@pytest.mark.parametrize(
    "listing,expected",
    [
        (
            "worktree /main\nbranch refs/heads/main\n\nworktree /dedicated task\nbranch refs/heads/codex/task",
            WorktreeRegistration(True, True),
        ),
        (
            "worktree /main\nbranch refs/heads/main\n\nworktree /dedicated task\nbranch refs/heads/codex/other",
            WorktreeRegistration(False, False),
        ),
        (
            "worktree /main\nbranch refs/heads/main\n\nworktree /other\nbranch refs/heads/codex/task",
            WorktreeRegistration(False, False),
        ),
        (
            "worktree /dedicated task\nbranch refs/heads/codex/task\n\nworktree /main\nbranch refs/heads/main",
            WorktreeRegistration(True, False),
        ),
        (
            "worktree /dedicated task\nbranch refs/heads/codex/task",
            WorktreeRegistration(True, False),
        ),
        ("worktree /main\nbranch refs/heads/main", WorktreeRegistration(False, False)),
    ],
)
def test_registration_evidence_translation(monkeypatch, listing, expected):
    monkeypatch.setattr(dispatch_runtime, "git", lambda *args: listing)
    assert DispatchRuntime().registration(WORKTREE, "codex/task") == expected
