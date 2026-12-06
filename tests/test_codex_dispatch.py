import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from commander.application.dispatch.telemetry import summarize_usage
from commander.infrastructure.dispatch.invocation_reader import invocation_evidence
from commander.interfaces.cli.dispatch import usage_response


def telemetry(runs):
    return usage_response(
        summarize_usage(
            tuple(invocation_evidence(run.name, result) for run, result in runs)
        ),
        {run.name: result for run, result in runs},
    )


SCRIPT = Path(__file__).resolve().parents[1] / "app" / "scripts" / "codex_dispatch.py"


def call(*argv, cwd=None, env=None):
    return subprocess.run(
        argv, cwd=cwd, env=env, text=True, capture_output=True, check=False
    )


@pytest.fixture
def setup(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (
        ("init",),
        ("config", "user.name", "Test"),
        ("config", "user.email", "test@example.invalid"),
        ("remote", "add", "origin", "https://github.com/test/repo.git"),
    ):
        assert call("git", *args, cwd=repo).returncode == 0
    (repo / "file").write_text("base")
    assert call("git", "add", "file", cwd=repo).returncode == 0
    assert call("git", "commit", "-m", "base", cwd=repo).returncode == 0
    base = call("git", "rev-parse", "HEAD", cwd=repo).stdout.strip()
    work = tmp_path / "work"
    assert (
        call(
            "git", "worktree", "add", "-b", "codex/task", str(work), cwd=repo
        ).returncode
        == 0
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "codex"
    fake.write_text("""#!/usr/bin/env python3
import json, os, sys, time
if sys.argv[1:] == ["--version"]:
 print(os.environ.get("VERSION", "codex-cli 0.174.0")); sys.exit(int(os.environ.get("VERSION_RC", "0")))
with open(os.environ["CAPTURE"], "a") as f:
 f.write(json.dumps({"args": sys.argv[1:], "stdin": sys.stdin.read()}) + "\\n")
print(json.dumps({"type":"thread.started", "thread_id":"11111111-1111-1111-1111-111111111111"}), flush=True)
print(json.dumps({"type":"turn.started"}), flush=True)
print(json.dumps({"type":"item.started"}), flush=True)
if os.environ.get("DELAY"): time.sleep(2)
if os.environ.get("COMMIT"):
 import subprocess
 with open("file", "w") as f: f.write("committed change")
 subprocess.run(["git", "add", "file"], check=True)
 subprocess.run(["git", "commit", "-m", "fake change"], check=True, stdout=sys.stderr)
print(json.dumps({"type":"turn.completed", "usage":{"input_tokens":100,"cached_input_tokens":40,"output_tokens":10}}), flush=True)
sys.exit(int(os.environ.get("RC", "0")))
""")
    fake.chmod(0o755)
    env = {
        **os.environ,
        "HOME": str(home),
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "CAPTURE": str(tmp_path / "capture"),
    }
    prompt = tmp_path / "prompt"
    prompt.write_text("Do the approved task")
    auth = tmp_path / "auth.json"
    record = {
        "task": "TASK-1",
        "repository": "test/repo",
        "base": base,
        "branch": "codex/task",
        "worktree": str(work),
        "model": "example-model",
        "effort": "medium",
        "network": "false",
        "reviewer": "auto_review",
        "operation": "start",
        "prompt_sha256": hashlib.sha256(prompt.read_bytes()).hexdigest(),
        "approved": True,
    }
    auth.write_text(json.dumps(record))
    opts = [
        "--task",
        "TASK-1",
        "--repository",
        "test/repo",
        "--base",
        base,
        "--branch",
        "codex/task",
        "--worktree",
        str(work),
        "--model",
        "example-model",
        "--effort",
        "medium",
        "--network",
        "false",
        "--prompt",
        str(prompt),
        "--authorization",
        str(auth),
    ]
    return {
        "env": env,
        "opts": opts,
        "record": record,
        "auth": auth,
        "home": home,
        "work": work,
        "tmp": tmp_path,
    }


def dispatch(fixture, *args):
    return call(sys.executable, str(SCRIPT), *args, env=fixture["env"])


@pytest.mark.parametrize(
    ("version", "returncode"),
    [
        ("codex-cli 0.161.0", "0"),
        ("codex-cli 0.175.0", "0"),
        ("codex-cli 0.174.0-preview", "0"),
        ("", "0"),
        ("codex-cli 0.174.0", "1"),
        (None, None),
    ],
    ids=["old", "unexpected", "preview", "empty", "failed", "missing"],
)
def test_version_refuses_before_model_process_or_run_evidence(
    setup, version, returncode
):
    if version is None:
        bindir = setup["tmp"] / "bin"
        (bindir / "codex").unlink()
        (bindir / "git").symlink_to(shutil.which("git"))
        setup["env"]["PATH"] = str(bindir)
    else:
        setup["env"].update(VERSION=version, VERSION_RC=returncode)
    result = dispatch(setup, "start", *setup["opts"])
    assert result.returncode == 1
    expected = (
        "local operation failed"
        if version is None
        else "Codex CLI version unavailable or mismatched"
    )
    assert expected in result.stderr
    assert not (setup["tmp"] / "capture").exists()
    root = setup["home"] / ".local/state/commander-dispatch/TASK-1"
    assert not list(root.glob("run-*"))


def test_start_resume_argv_logs_and_status(setup):
    r = dispatch(setup, "start", *setup["opts"])
    assert r.returncode == 0, r.stderr
    capture = [
        json.loads(line) for line in (setup["tmp"] / "capture").read_text().splitlines()
    ]
    argv = capture[0]["args"]
    assert argv[:14] == [
        "exec",
        "-m",
        "example-model",
        "-c",
        'model_reasoning_effort="medium"',
        "-c",
        'sandbox_mode="workspace-write"',
        "-c",
        "sandbox_workspace_write.network_access=false",
        "-c",
        'approval_policy="on-request"',
        "-c",
        'approvals_reviewer="auto_review"',
        "--json",
    ]
    assert argv[-1] == "Do the approved task" and capture[0]["stdin"] == ""
    assert dispatch(setup, "start", *setup["opts"]).returncode == 1
    record = {
        **setup["record"],
        "operation": "resume",
        "prior_invocation": "run-000001",
        "session": "11111111-1111-1111-1111-111111111111",
    }
    setup["auth"].write_text(json.dumps(record))
    r = dispatch(
        setup,
        "resume",
        *setup["opts"],
        "--session",
        "11111111-1111-1111-1111-111111111111",
    )
    assert r.returncode == 0, r.stderr
    capture = [
        json.loads(line) for line in (setup["tmp"] / "capture").read_text().splitlines()
    ]
    assert capture[1]["args"][-3:] == [
        "resume",
        "11111111-1111-1111-1111-111111111111",
        "Do the approved task",
    ]
    status = json.loads(dispatch(setup, "status", "--task", "TASK-1").stdout)
    assert status["state"] == "STOPPED_RECONCILE"
    assert status["usage"]["total"]["input_tokens"] is None
    assert status["usage"]["ambiguous_duplicate_records"]
    root = setup["home"] / ".local/state/commander-dispatch/TASK-1"
    for name in ("run-000001", "run-000002"):
        metadata = json.loads((root / name / "invocation.json").read_text())
        assert metadata["codex_version"] == "codex-cli 0.174.0"
    assert (root / "run-000001/prompt.txt").read_text() == "Do the approved task"
    assert (root / "run-000002/events.jsonl").exists()
    assert root.stat().st_mode & 0o077 == 0


def test_authority_and_required_arguments_fail_closed(setup):
    setup["record"]["network"] = "true"
    setup["auth"].write_text(json.dumps(setup["record"]))
    assert dispatch(setup, "start", *setup["opts"]).returncode == 1
    assert not (setup["tmp"] / "capture").exists()
    assert dispatch(setup, "start", "--task", "TASK-1").returncode == 2


def test_failure_and_malformed_state_refuse_resume(setup):
    setup["env"]["RC"] = "2"
    assert dispatch(setup, "start", *setup["opts"]).returncode == 1
    root = setup["home"] / ".local/state/commander-dispatch/TASK-1/run-000001"
    assert json.loads((root / "outcome.json").read_text())["exit_code"] == 2
    with (root / "events.jsonl").open("a") as stream:
        stream.write('{"type":')
    status = json.loads(dispatch(setup, "status", "--task", "TASK-1").stdout)
    assert status["state"] == "AMBIGUOUS_RECONCILE"
    setup["auth"].write_text(
        json.dumps(
            {
                **setup["record"],
                "operation": "resume",
                "prior_invocation": "run-000001",
                "session": "11111111-1111-1111-1111-111111111111",
            }
        )
    )
    assert (
        dispatch(
            setup,
            "resume",
            *setup["opts"],
            "--session",
            "11111111-1111-1111-1111-111111111111",
        ).returncode
        == 1
    )


def test_concurrent_launch_refused_and_running_truthful(setup):
    setup["env"]["DELAY"] = "1"
    proc = subprocess.Popen(
        [sys.executable, str(SCRIPT), "start", *setup["opts"]],
        env=setup["env"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    import time

    try:
        for _ in range(100):
            result = dispatch(setup, "status", "--task", "TASK-1")
            if (
                result.returncode == 0
                and json.loads(result.stdout)["state"] == "RUNNING"
            ):
                break
            time.sleep(0.02)
        else:
            pytest.fail("fake process did not reach verified RUNNING")
        assert dispatch(setup, "start", *setup["opts"]).returncode == 1
    finally:
        proc.communicate(timeout=10)


def test_mismatches_and_stale_state(setup):
    wrong = list(setup["opts"])
    wrong[wrong.index("--base") + 1] = "0" * 40
    assert dispatch(setup, "start", *wrong).returncode == 1
    wrong = list(setup["opts"])
    wrong[wrong.index("--repository") + 1] = "other/repo"
    assert dispatch(setup, "start", *wrong).returncode == 1
    assert dispatch(setup, "start", *setup["opts"]).returncode == 0
    setup["auth"].write_text(
        json.dumps(
            {
                **setup["record"],
                "operation": "resume",
                "prior_invocation": "run-000001",
                "session": "22222222-2222-2222-2222-222222222222",
            }
        )
    )
    assert (
        dispatch(
            setup,
            "resume",
            *setup["opts"],
            "--session",
            "22222222-2222-2222-2222-222222222222",
        ).returncode
        == 1
    )
    assert len((setup["tmp"] / "capture").read_text().splitlines()) == 1


def test_state_in_git_tree_is_rejected_before_creation(setup):
    setup["env"]["HOME"] = str(setup["work"])
    assert dispatch(setup, "start", *setup["opts"]).returncode == 1
    assert not (setup["work"] / ".local").exists()


def test_usage_weighted_missing_zero_unknown_and_incomplete():
    meta = {"model": "m", "effort": "medium"}
    runs = [
        (
            Path("run-1"),
            {
                "metadata": meta,
                "malformed": False,
                "events": [
                    {
                        "type": "turn.completed",
                        "usage": {
                            "input_tokens": 100,
                            "cached_input_tokens": 50,
                            "output_tokens": 20,
                            "reasoning_output_tokens": 5,
                            "extra": 1,
                        },
                    }
                ],
            },
        ),
        (
            Path("run-2"),
            {
                "metadata": meta,
                "malformed": False,
                "events": [
                    {
                        "type": "turn.completed",
                        "usage": {
                            "input_tokens": 300,
                            "cached_input_tokens": 30,
                            "output_tokens": 10,
                            "reasoning_output_tokens": 2,
                        },
                    }
                ],
            },
        ),
    ]
    result = telemetry(runs)
    assert result["total"]["input_tokens"] == 400
    assert result["total"]["cache_hit_percent"] == 20
    assert result["total"]["uncached_input_tokens"] == 320
    assert result["total"]["output_tokens"] == 30
    assert result["total"]["cache_write_input_tokens"] is None
    assert result["turns"][0]["unknown_fields_present"]
    zero = telemetry(
        [
            (
                Path("run"),
                {
                    "metadata": meta,
                    "malformed": False,
                    "events": [
                        {
                            "type": "turn.completed",
                            "usage": {"input_tokens": 0, "cached_input_tokens": 0},
                        }
                    ],
                },
            )
        ]
    )
    assert zero["total"]["input_tokens"] == 0
    assert zero["total"]["cache_hit_percent"] is None
    failed = telemetry(
        [
            (
                Path("run"),
                {
                    "metadata": meta,
                    "malformed": False,
                    "events": [{"type": "turn.failed"}],
                },
            )
        ]
    )
    assert failed["turns"][0]["outcome"] == "turn.failed"
    assert failed["total"]["input_tokens"] is None
    incomplete = telemetry(
        [*runs, (Path("run-3"), {"metadata": meta, "malformed": True, "events": []})]
    )
    assert incomplete["total"]["input_tokens"] is None
    assert incomplete["incomplete_invocations"] == ["run-3"]


def test_missing_outcome_is_ambiguous_and_never_resumed(setup):
    assert dispatch(setup, "start", *setup["opts"]).returncode == 0
    run = setup["home"] / ".local/state/commander-dispatch/TASK-1/run-000001"
    (run / "outcome.json").unlink()
    status = json.loads(dispatch(setup, "status", "--task", "TASK-1").stdout)
    assert status["state"] == "AMBIGUOUS_RECONCILE"
    session = "11111111-1111-1111-1111-111111111111"
    setup["auth"].write_text(
        json.dumps(
            {
                **setup["record"],
                "operation": "resume",
                "prior_invocation": "run-000001",
                "session": session,
            }
        )
    )
    assert (
        dispatch(setup, "resume", *setup["opts"], "--session", session).returncode == 1
    )
    assert len((setup["tmp"] / "capture").read_text().splitlines()) == 1


def test_resume_authorization_is_bound_to_prior_invocation(setup):
    assert dispatch(setup, "start", *setup["opts"]).returncode == 0
    session = "11111111-1111-1111-1111-111111111111"
    record = {
        **setup["record"],
        "operation": "resume",
        "session": session,
        "prior_invocation": "run-000001",
    }
    setup["auth"].write_text(json.dumps(record))
    assert (
        dispatch(setup, "resume", *setup["opts"], "--session", session).returncode == 0
    )
    assert (
        dispatch(setup, "resume", *setup["opts"], "--session", session).returncode == 1
    )
    assert len((setup["tmp"] / "capture").read_text().splitlines()) == 2
    record["prior_invocation"] = "run-000002"
    setup["auth"].write_text(json.dumps(record))
    assert (
        dispatch(setup, "resume", *setup["opts"], "--session", session).returncode == 0
    )
    assert len((setup["tmp"] / "capture").read_text().splitlines()) == 3


def test_invalid_usage_relationships_do_not_get_masked():
    meta = {"model": "m", "effort": "medium"}
    runs = [
        (
            Path(f"run-{i}"),
            {
                "metadata": meta,
                "malformed": False,
                "events": [{"type": "turn.completed", "usage": usage}],
            },
        )
        for i, usage in enumerate(
            [
                {
                    "input_tokens": 100,
                    "cached_input_tokens": 150,
                    "output_tokens": 10,
                    "reasoning_output_tokens": 20,
                },
                {
                    "input_tokens": 300,
                    "cached_input_tokens": 0,
                    "output_tokens": 10,
                    "reasoning_output_tokens": 0,
                },
            ]
        )
    ]
    result = telemetry(runs)
    assert result["total"]["input_tokens"] == 400
    assert result["total"]["cached_input_tokens"] is None
    assert result["total"]["cache_hit_percent"] is None
    assert result["total"]["uncached_input_tokens"] is None
    assert result["total"]["output_tokens"] == 20
    assert result["total"]["reasoning_output_tokens"] is None


def test_change_evidence_clean_dirty_resume_and_commit(setup):
    assert dispatch(setup, "start", *setup["opts"]).returncode == 0
    status = json.loads(dispatch(setup, "status", "--task", "TASK-1").stdout)
    assert status["change_evidence"] == "unchanged"
    (setup["work"] / "file").write_text("existing dirty work")
    session = "11111111-1111-1111-1111-111111111111"
    record = {
        **setup["record"],
        "operation": "resume",
        "session": session,
        "prior_invocation": "run-000001",
    }
    setup["auth"].write_text(json.dumps(record))
    assert (
        dispatch(setup, "resume", *setup["opts"], "--session", session).returncode == 0
    )
    status = json.loads(dispatch(setup, "status", "--task", "TASK-1").stdout)
    assert status["change_evidence"] == "unknown"
    assert call("git", "checkout", "--", "file", cwd=setup["work"]).returncode == 0
    setup["env"]["COMMIT"] = "1"
    record["prior_invocation"] = "run-000002"
    setup["auth"].write_text(json.dumps(record))
    assert (
        dispatch(setup, "resume", *setup["opts"], "--session", session).returncode == 0
    )
    status = json.loads(dispatch(setup, "status", "--task", "TASK-1").stdout)
    assert status["change_evidence"] == "changed"
    assert call("git", "status", "--porcelain", cwd=setup["work"]).stdout == ""


def test_legacy_status_preserves_raw_values_outside_typed_evidence(setup):
    assert dispatch(setup, "start", *setup["opts"]).returncode == 0
    run = setup["home"] / ".local/state/commander-dispatch/TASK-1/run-000001"
    metadata = json.loads((run / "invocation.json").read_text())
    metadata.update(
        model={"unexpected": "model"}, effort=["medium"], session={"bad": 1}
    )
    (run / "invocation.json").write_text(json.dumps(metadata))
    events = [
        json.loads(line) for line in (run / "events.jsonl").read_text().splitlines()
    ]
    events[0]["thread_id"] = {"bad": 1}
    (run / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    outcome = json.loads((run / "outcome.json").read_text())
    outcome["exit_code"] = {"legacy": "exit"}
    (run / "outcome.json").write_text(json.dumps(outcome))
    response = dispatch(setup, "status", "--task", "TASK-1")
    assert response.returncode == 0, response.stderr
    status = json.loads(response.stdout)
    assert status["state"] == "AMBIGUOUS_RECONCILE"
    assert status["session"] is None
    assert status["exit_code"] == {"legacy": "exit"}
    assert status["usage"]["turns"][0]["model"] == {"unexpected": "model"}
    assert status["usage"]["turns"][0]["effort"] == ["medium"]


def test_legacy_status_keeps_missing_terminal_model_failure(setup):
    assert dispatch(setup, "start", *setup["opts"]).returncode == 0
    path = (
        setup["home"]
        / ".local/state/commander-dispatch/TASK-1/run-000001/invocation.json"
    )
    metadata = json.loads(path.read_text())
    del metadata["model"]
    path.write_text(json.dumps(metadata))
    response = dispatch(setup, "status", "--task", "TASK-1")
    assert response.returncode == 1
    assert "KeyError: 'model'" in response.stderr
    assert not response.stdout


@pytest.mark.parametrize(
    "case,refusal",
    [
        ("start", None),
        ("resume", None),
        ("https-no-suffix", None),
        ("ssh", None),
        ("symlink", None),
        ("extra-fields", None),
        ("task", "Invalid task ID"),
        ("base", "Invalid base"),
        ("repository", "Invalid repository"),
        ("branch", "Invalid task branch"),
        ("missing-worktree", "OS"),
        ("nested-worktree", "Worktree mismatch"),
        ("wrong-branch", "Branch mismatch"),
        ("wrong-origin", "Repository mismatch"),
        ("primary-worktree", "Dedicated worktree required"),
        ("dirty", "Start requires a clean worktree"),
        ("ahead", "Start requires exact base HEAD"),
        ("ancestor", "Git verification failed"),
        ("missing-record", "Missing or invalid record"),
        ("malformed-record", "Missing or invalid record"),
        ("list-record", "Invalid record"),
        ("missing-prompt", "OS"),
        ("digest", "Authorization record does not match invocation"),
        ("session", "Invalid session ID"),
        ("prior", "Resume authorization must identify the prior invocation"),
        ("model", "Invalid model"),
        ("effort", "Invalid effort"),
        ("record-before-prompt", "Missing or invalid record"),
        ("prompt-before-session", "OS"),
        ("session-before-prior", "Invalid session ID"),
        ("auth-before-model", "Authorization record does not match invocation"),
    ]
    + [
        (f"field:{name}", "Authorization record does not match invocation")
        for name in (
            "task",
            "repository",
            "base",
            "branch",
            "worktree",
            "model",
            "effort",
            "network",
            "reviewer",
            "operation",
            "prompt_sha256",
            "approved",
        )
    ],
)
def test_preflight_contract_without_lifecycle_effects(setup, case, refusal):
    import argparse

    from commander.application.dispatch.evidence import ReadRefusal
    from commander.application.dispatch.preflight import (
        AssignmentBinding,
        VerifiedAssignment,
    )
    from commander.composition.dispatch_deps import preflight_dependencies
    from commander.interfaces.cli.assignment import assignment_request

    args = argparse.Namespace(
        command="start",
        session=None,
        **{
            setup["opts"][i][2:]: setup["opts"][i + 1]
            for i in range(0, len(setup["opts"]), 2)
        },
    )
    record = setup["record"]
    work = setup["work"]
    repo = setup["tmp"] / "repo"
    if case in (
        "resume",
        "session",
        "prior",
        "prompt-before-session",
        "session-before-prior",
    ):
        args.command = "resume"
        args.session = "11111111-1111-1111-1111-111111111111"
        record.update(
            operation="resume", session=args.session, prior_invocation="run-000001"
        )
    if case in ("task", "base", "repository", "branch"):
        setattr(args, case, "!")
        args.worktree = "missing"
    elif case == "missing-worktree":
        args.worktree = str(work / "missing")
    elif case == "nested-worktree":
        (work / "nested").mkdir()
        args.worktree = str(work / "nested")
    elif case == "symlink":
        link = setup["tmp"] / "linked"
        link.symlink_to(work, target_is_directory=True)
        args.worktree = str(link)
    elif case == "wrong-branch":
        args.branch = "codex/other"
    elif case in ("wrong-origin", "https-no-suffix", "ssh"):
        origin = {
            "wrong-origin": "https://github.com/other/repo.git",
            "https-no-suffix": "https://github.com/test/repo",
            "ssh": "git@github.com:test/repo.git",
        }[case]
        assert (
            call("git", "remote", "set-url", "origin", origin, cwd=repo).returncode == 0
        )
    elif case == "primary-worktree":
        assert call("git", "branch", "-m", "codex/primary", cwd=repo).returncode == 0
        args.worktree, args.branch = str(repo), "codex/primary"
    elif case == "dirty":
        (work / "file").write_text("dirty")
    elif case == "ahead":
        assert (
            call("git", "commit", "--allow-empty", "-m", "ahead", cwd=work).returncode
            == 0
        )
    elif case == "ancestor":
        args.session = "11111111-1111-1111-1111-111111111111"
        args.command = "resume"
        args.base = "f" * 40
    elif case == "extra-fields":
        record.update(
            session=["ignored"], prior_invocation=False, extra={"ignored": True}
        )
    elif case in ("model", "effort"):
        setattr(args, case, "!")
        record[case] = "!"
    elif case in ("session", "prompt-before-session", "session-before-prior"):
        args.session = "!"
        record["prior_invocation"] = None
    elif case == "prior":
        record["prior_invocation"] = 123
    elif case == "digest":
        record["prompt_sha256"] = "0" * 64
    elif case.startswith("field:"):
        record[case.split(":")[1]] = 1
    elif case == "auth-before-model":
        args.model = "!"
    setup["auth"].write_text(json.dumps(record))
    if case in ("missing-record", "record-before-prompt"):
        setup["auth"].unlink()
    elif case == "malformed-record":
        setup["auth"].write_text("{")
    elif case == "list-record":
        setup["auth"].write_text("[]")
    if case in ("missing-prompt", "record-before-prompt", "prompt-before-session"):
        Path(args.prompt).unlink()

    request = assignment_request(args)
    if refusal is None:
        assert preflight_dependencies().execute(request) == VerifiedAssignment(
            AssignmentBinding(
                "TASK-1",
                "test/repo",
                setup["record"]["base"],
                "codex/task",
                str(work.resolve()),
                "example-model",
                "medium",
                "false",
                "auto_review",
                args.command,
                hashlib.sha256(b"Do the approved task").hexdigest(),
            ),
            args.session if args.command == "resume" else None,
            "run-000001" if args.command == "resume" else None,
        )
    elif refusal == "OS":
        with pytest.raises(FileNotFoundError):
            preflight_dependencies().execute(request)
    else:
        with pytest.raises(ReadRefusal) as error:
            preflight_dependencies().execute(request)
        assert str(error.value) == refusal
    assert not (setup["home"] / ".local/state/commander-dispatch").exists()
    assert not (setup["tmp"] / "capture").exists()
    if refusal is not None:
        result = dispatch(
            setup,
            args.command,
            *[
                item
                for name in (
                    "task",
                    "repository",
                    "base",
                    "branch",
                    "worktree",
                    "model",
                    "effort",
                    "network",
                    "prompt",
                    "authorization",
                )
                for item in ("--" + name, getattr(args, name))
            ],
            *(["--session", args.session or "!"] if args.command == "resume" else []),
        )
        assert result.returncode == 1
        message = "local operation failed" if refusal == "OS" else refusal
        assert result.stderr.strip() == f"dispatch refused: {message}"
        assert not result.stdout
        assert not (setup["home"] / ".local/state/commander-dispatch").exists()
        assert not (setup["tmp"] / "capture").exists()


def test_inherited_locks_survive_dispatcher_crash_and_require_reconciliation(setup):
    import time

    setup["env"]["DELAY"] = "1"
    parent = subprocess.Popen(
        [sys.executable, str(SCRIPT), "start", *setup["opts"]],
        env=setup["env"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    run = setup["home"] / ".local/state/commander-dispatch/TASK-1/run-000001"
    try:
        deadline = time.monotonic() + 5
        while (
            not (run / "events.jsonl").exists()
            or "item.started" not in (run / "events.jsonl").read_text()
        ):
            assert time.monotonic() < deadline
            time.sleep(0.02)
        parent.kill()
        parent.wait(timeout=5)
        refused = dispatch(setup, "start", *setup["opts"])
        assert "Another task invocation is active" in refused.stderr
        status = dispatch(setup, "status", "--task", "TASK-1")
        assert json.loads(status.stdout)["state"] == "RUNNING"
        time.sleep(2.2)
        assert not (run / "outcome.json").exists()
        record = setup["record"]
        record.update(
            operation="resume",
            session="11111111-1111-1111-1111-111111111111",
            prior_invocation="run-000001",
        )
        setup["auth"].write_text(json.dumps(record))
        resumed = dispatch(
            setup, "resume", *setup["opts"], "--session", record["session"]
        )
        assert "manual reconciliation" in resumed.stderr
        assert not (run.parent / "run-000002").exists()
    finally:
        if parent.poll() is None:
            parent.kill()
        parent.communicate(timeout=5)


def test_cross_task_worktree_reuse_is_refused_before_second_journal(setup):
    assert dispatch(setup, "start", *setup["opts"]).returncode == 0
    setup["record"]["task"] = "TASK-2"
    setup["auth"].write_text(json.dumps(setup["record"]))
    opts = list(setup["opts"])
    opts[opts.index("--task") + 1] = "TASK-2"
    result = dispatch(setup, "start", *opts)
    assert "Worktree belongs to another task" in result.stderr
    root = setup["home"] / ".local/state/commander-dispatch/TASK-2"
    assert not list(root.glob("run-*"))


@pytest.mark.parametrize("operation", ["start", "resume"])
@pytest.mark.parametrize("exit_code", [0, 7])
def test_direct_lifecycle_keeps_private_records_and_child_permissions(
    setup, operation, exit_code
):
    from commander.application.monitor.queries import DetailRequest
    from commander.composition.monitor_deps import monitor_queries
    from commander.infrastructure.monitor.reader import final_message
    from commander.interfaces.monitor.http import detail_response

    # Replace the final file like a child performing an atomic write: a private
    # precreated final.txt alone would not establish the child's creation mask.
    fake = setup["tmp"] / "bin/codex"
    fake.write_text(
        fake.read_text().replace(
            'with open(os.environ["CAPTURE"], "a") as f:',
            """from pathlib import Path
final = Path(sys.argv[sys.argv.index("-o") + 1])
replacement = final.with_suffix(".replacement")
replacement.write_text("private final")
os.replace(replacement, final)
with open(os.environ["CAPTURE"], "a") as f:""",
        )
    )
    values = {
        setup["opts"][i][2:]: setup["opts"][i + 1]
        for i in range(0, len(setup["opts"]), 2)
    }
    if operation == "resume":
        started = dispatch(setup, "start", *setup["opts"])
        assert started.returncode == 0, started.stderr
        values["session"] = "11111111-1111-1111-1111-111111111111"
        setup["record"].update(
            operation="resume",
            session=values["session"],
            prior_invocation="run-000001",
        )
        setup["auth"].write_text(json.dumps(setup["record"]))
    setup["env"]["RC"] = str(exit_code)
    program = """
import json, os, sys
from dataclasses import asdict
from commander.application.dispatch.preflight import StartAssignment, ResumeAssignment
from commander.composition.dispatch_deps import execution_dependencies
os.umask(0o022)
start, resume = execution_dependencies()
values = json.loads(sys.argv[1])
if "session" in values:
    result = resume.execute(ResumeAssignment(**values))
else:
    result = start.execute(StartAssignment(**values))
assert os.umask(0o022) == 0o022, "lifecycle changed caller umask"
print(json.dumps(asdict(result)))
"""
    # Keep umask changes in a disposable caller, away from the pytest process.
    result = call(
        sys.executable,
        "-c",
        program,
        json.dumps(values),
        cwd=SCRIPT.parents[1],
        env=setup["env"],
    )
    assert result.returncode == 0, result.stderr
    response = json.loads(result.stdout)
    assert response["exit_code"] == exit_code
    run = Path(response["log_directory"])
    assert {path.name for path in run.iterdir()} == {
        "invocation.json",
        "process.json",
        "outcome.json",
        "prompt.txt",
        "final.txt",
        "events.jsonl",
        "stderr.log",
    }
    for path in run.iterdir():
        assert path.stat().st_mode & 0o777 == 0o600, path.name
    root = run.parent.parent
    for path in (root / "registry.lock", run.parent / "lock"):
        assert path.stat().st_mode & 0o777 == 0o600, path.name
    for directory in (root, run.parent, run):
        assert directory.stat().st_mode & 0o777 == 0o700
    detail = detail_response(
        monitor_queries(root).detail.execute(DetailRequest("TASK-1", run.name))
    )
    assert detail["exit_code"] == exit_code
    assert detail["state"] == "Stopped - reconcile"
    assert final_message(run) == "private final"
