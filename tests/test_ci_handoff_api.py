"""Offline Automation identities, provenance, and partial-effect recovery."""

import copy
import fcntl
import json
from dataclasses import replace
from urllib.parse import parse_qs, urlsplit

import pytest

from scripts import ci_handoff_api as handoff
from scripts.ci_handoff import Reconcile, Verdict, evaluate_ci
from tests import test_ci_handoff as core

BASE, HEAD, MERGE = core.BASE, core.HEAD, core.MERGE
assignment = core.assignment
candidate = core.candidate
inspection = core.inspection
pr = core.pr
runs = core.runs


def checkout(sha, number=None):
    ref = f"refs/remotes/pull/{number}/merge" if number else "codex/task-1"
    return (
        f"2026-12-03T08:05:13.1Z [command]/usr/bin/git checkout --progress --force {ref}\n"
        "2026-12-03T08:05:13.2Z [command]/usr/bin/git log -1 --format=%H\n"
        f"2026-12-03T08:05:13.3Z {sha}\n"
    )


class FakeApi:
    github_bot_id = 1234
    notion_bot_id = "automation-bot"

    def __init__(self):
        self.comments = {"github": [], "notion": []}
        self.status = "In Progress"
        self.writes = []
        self.fail = None
        self.persist = True

    def request(self, service, method, path, body=None):
        if method == "GET":
            rows = copy.deepcopy(self.comments[service])
            return rows if service == "github" else {"results": rows, "has_more": False}
        self.writes.append((service, method, path, body))
        if method == "PATCH":
            if self.persist:
                self.status = body["properties"]["Status"]["status"]["name"]
            row = {}
        else:
            row = {"id": len(self.comments[service]) + 1}
            if service == "github":
                row.update(
                    body=body["body"],
                    user={"id": self.github_bot_id},
                    issue_url="https://api.github.com" + path.removesuffix("/comments"),
                    html_url="https://github.com"
                    + path.removeprefix("/repos")
                    .removesuffix("/comments")
                    .replace("/issues/", "/pull/")
                    + f"#issuecomment-{row['id']}",
                )
            else:
                row.update(
                    rich_text=body["rich_text"],
                    created_by={"id": self.notion_bot_id},
                    parent=body["parent"],
                )
            if self.persist:
                self.comments[service].append(row)
        if self.fail == (service, method):
            raise Reconcile("simulated ambiguous transport result")
        return row


@pytest.fixture
def authority(assignment):
    return {
        "approved": True,
        "task": assignment.task,
        "repository": assignment.repository,
        "approved_base": BASE,
        "launch_base": BASE,
        "branch": assignment.branch,
        "invocation": assignment.invocation,
        "notion_page": assignment.notion_page,
        "allowed_paths": sorted(assignment.allowed_paths),
        "notion_contract_sha256": "a" * 64,
        "pr_number": 215,
        "worktree": "/unused",
    }


@pytest.mark.parametrize("failure", [False, True])
def test_pass_fail_exact_notices_and_duplicate_reconciliation(
    tmp_path, authority, candidate, pr, runs, failure
):
    if failure:
        runs = (
            replace(
                runs[0],
                conclusion="failure",
                jobs=(
                    replace(runs[0].jobs[0], conclusion="failure"),
                    *runs[0].jobs[1:],
                ),
            ),
            runs[1],
        )
    decision = evaluate_ci(candidate, pr, runs)
    api = FakeApi()

    def recheck(allowed):
        assert api.status in allowed
        return api.status

    journal = tmp_path / "handoff.json"
    for _ in range(2):
        event = handoff.reconcile_effects(
            api, authority, candidate, decision, journal, recheck
        )
        assert event == ("CI_FAILED" if failure else "READY_FOR_TL_REVIEW")
    assert api.status == ("Blocked" if failure else "Review")
    assert len(api.writes) == 3
    body = api.comments["github"][0]["body"]
    assert HEAD in body and MERGE in body and "Python tests" in body
    assert "/actions/runs/100/attempts/1" in body
    assert json.loads(journal.read_text())["effects"] == {
        "github": "done",
        "notion": "done",
        "status": "done",
    }


@pytest.mark.parametrize(
    "failure", [("github", "POST"), ("notion", "POST"), ("notion", "PATCH")]
)
def test_ambiguous_effect_reconciles_without_repeating_mutation(
    tmp_path, authority, candidate, pr, runs, failure
):
    api = FakeApi()
    api.fail = failure
    decision = evaluate_ci(candidate, pr, runs)

    def recheck(allowed):
        assert api.status in allowed
        return api.status

    journal = tmp_path / "handoff.json"
    with pytest.raises(Reconcile, match="ambiguous"):
        handoff.reconcile_effects(api, authority, candidate, decision, journal, recheck)
    api.fail = None
    assert (
        handoff.reconcile_effects(api, authority, candidate, decision, journal, recheck)
        == "READY_FOR_TL_REVIEW"
    )
    assert len(api.writes) == 3


@pytest.mark.parametrize(
    "service,method", [("github", "POST"), ("notion", "POST"), ("notion", "PATCH")]
)
def test_uncertain_missing_effect_is_never_replayed(
    tmp_path, authority, candidate, pr, runs, service, method
):
    api = FakeApi()
    api.fail = (service, method)
    decision = evaluate_ci(candidate, pr, runs)

    def recheck(allowed):
        assert api.status in allowed
        return api.status

    journal = tmp_path / "handoff.json"
    with pytest.raises(Reconcile):
        handoff.reconcile_effects(api, authority, candidate, decision, journal, recheck)
    if method == "POST":
        api.comments[service].clear()
    else:
        api.status = "In Progress"
    count = len(api.writes)
    api.fail = None
    with pytest.raises(Reconcile, match="never replay|reconcile only"):
        handoff.reconcile_effects(api, authority, candidate, decision, journal, recheck)
    assert len(api.writes) == count


@pytest.mark.parametrize(
    "change", ["body", "actor", "association", "duplicate", "rerun", "status"]
)
def test_conflicting_or_changed_evidence_cannot_overwrite_handoff(
    tmp_path, authority, candidate, pr, runs, change
):
    api = FakeApi()
    decision = evaluate_ci(candidate, pr, runs)

    def recheck(allowed):
        if api.status not in allowed:
            raise Reconcile("Current task ineligible")
        return api.status

    journal = tmp_path / "handoff.json"
    handoff.reconcile_effects(api, authority, candidate, decision, journal, recheck)
    if change == "body":
        api.comments["github"][0]["body"] += "tampered"
    elif change == "actor":
        api.comments["github"][0]["user"]["id"] = 1
    elif change == "association":
        api.comments["github"][0]["issue_url"] = (
            "https://api.github.com/repos/other/repo/issues/1"
        )
    elif change == "duplicate":
        api.comments["github"] *= 2
    elif change == "status":
        api.status = "Done"
    else:
        decision = evaluate_ci(candidate, pr, (replace(runs[0], attempt=2), runs[1]))
    with pytest.raises(Reconcile):
        handoff.reconcile_effects(api, authority, candidate, decision, journal, recheck)
    assert len(api.writes) == 3


def test_recheck_immediately_before_each_effect(
    tmp_path, authority, candidate, pr, runs
):
    api = FakeApi()
    calls = 0

    def recheck(allowed):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise Reconcile("HEAD changed")
        return api.status

    with pytest.raises(Reconcile, match="HEAD changed"):
        handoff.reconcile_effects(
            api,
            authority,
            candidate,
            evaluate_ci(candidate, pr, runs),
            tmp_path / "j.json",
            recheck,
        )
    assert api.writes == []


def test_pending_does_not_write_or_create_journal(
    tmp_path, authority, candidate, pr, runs
):
    api = FakeApi()
    journal = tmp_path / "j.json"
    assert (
        handoff.reconcile_effects(
            api,
            authority,
            candidate,
            evaluate_ci(candidate, pr, runs[:1]),
            journal,
            lambda _: "In Progress",
        )
        == "CI_PENDING"
    )
    assert not journal.exists() and not api.writes


@pytest.mark.parametrize(
    "log",
    [
        "",
        checkout(HEAD, 215),
        checkout(MERGE, 214),
        checkout(MERGE, 215) * 2,
        checkout(MERGE, 215) + f"Tested SHA: {HEAD}\n",
    ],
)
def test_run_head_metadata_cannot_replace_actual_merge_checkout(log):
    assert handoff.tested_checkout(log, MERGE, 215) is None


def test_real_runner_checkout_provenance():
    log = checkout(MERGE, 215)
    assert handoff.tested_checkout(log, MERGE, 215) == MERGE
    assert handoff.tested_checkout(checkout(HEAD), HEAD, None) == HEAD


def test_no_live_activation_or_credential_fallback(monkeypatch, tmp_path):
    monkeypatch.setenv("GITHUB_CODER_APP_ID", "must-not-use")
    monkeypatch.setattr(
        handoff.urllib.request,
        "build_opener",
        lambda *_: pytest.fail("network initialized"),
    )
    with pytest.raises(Reconcile, match="disabled"):
        handoff.Automation("builacviet/agent-dev-commander")
    with pytest.raises(Reconcile, match="disabled"):
        handoff.run_authorized({}, tmp_path)
    api = object.__new__(handoff.Automation)
    with pytest.raises(Reconcile, match="disabled"):
        api.request("notion", "POST", "/comments", {})


class EvidenceApi(FakeApi):
    def __init__(self, authority):
        super().__init__()
        self.authority = authority
        self.blocks = [
            {
                "id": "contract",
                "type": "paragraph",
                "paragraph": {"rich_text": [{"text": {"content": "approved scope"}}]},
                "has_children": False,
            }
        ]
        authority["notion_contract_sha256"] = handoff.contract_digest(self.blocks)
        self.pr = {
            "number": 215,
            "user": {"id": 352479980},
            "state": "open",
            "draft": True,
            "head": {
                "ref": authority["branch"],
                "sha": HEAD,
                "repo": {"full_name": authority["repository"]},
            },
            "base": {
                "ref": "main",
                "sha": BASE,
                "repo": {"full_name": authority["repository"]},
            },
            "merge_commit_sha": MERGE,
            "changed_files": 1,
            "body": "<!-- commander-local-evidence\n"
            + json.dumps(
                {
                    "task": authority["task"],
                    "notion_page": authority["notion_page"],
                    "tested_head": HEAD,
                    "handoff_status": "PR_OPENED / CI_PENDING",
                    "local_verification": "PASS",
                    "self_review_recorded": True,
                    "blockers": [],
                }
            )
            + "\n-->",
        }
        self.run_rows = [
            {
                "id": i,
                "run_number": i,
                "run_attempt": 1,
                "path": ".github/workflows/v1-ci.yml",
                "event": event,
                "head_sha": HEAD,
                "head_branch": authority["branch"],
                "repository": {"full_name": authority["repository"]},
                "status": "completed",
                "conclusion": "success",
                "pull_requests": [],
            }
            for i, event in ((100, "push"), (101, "pull_request"))
        ]
        self.job_change = {}
        self.log_change = None
        self.owner_gate = "Approved"
        self.files = [{"filename": "src/example.py"}]

    def request(self, service, method, path, body=None):
        parsed = urlsplit(path)
        path_only = parsed.path
        if method != "GET" or path_only.endswith("/comments"):
            return super().request(service, method, path, body)
        if service == "notion":
            if path_only.endswith("/children"):
                return {"results": self.blocks, "has_more": False}
            return {
                "id": self.authority["notion_page"],
                "properties": {
                    "Task ID": {"rich_text": [{"plain_text": self.authority["task"]}]},
                    "Owner Gate": {"select": {"name": self.owner_gate}},
                    "Status": {"status": {"name": self.status}},
                },
            }
        if path_only.endswith("/files"):
            return self.files
        if "/compare/" in path:
            return {"status": "ahead", "files": self.files}
        if path_only.endswith("/jobs"):
            run_id = int(path_only.split("/runs/")[1].split("/")[0])
            return {
                "jobs": [
                    {
                        "id": run_id * 10 + n,
                        "run_id": run_id,
                        "run_attempt": 1,
                        "name": name,
                        "status": "completed",
                        "conclusion": "success",
                        **self.job_change,
                    }
                    for n, name in enumerate(
                        sorted(handoff.WORKFLOWS[self.authority["repository"]][1])
                    )
                ]
            }
        if "/git/commits/" in path:
            return {
                "sha": MERGE,
                "parents": [{"sha": self.pr["base"]["sha"]}, {"sha": HEAD}],
            }
        if path_only.endswith("/actions/runs"):
            return (
                {"workflow_runs": copy.deepcopy(self.run_rows)}
                if parse_qs(parsed.query).get("page") == ["1"]
                else {"workflow_runs": []}
            )
        return copy.deepcopy(self.pr)

    def job_log(self, repository, job_id):
        if self.log_change is not None:
            return self.log_change
        return checkout(HEAD) if job_id < 1010 else checkout(MERGE, 215)


def test_api_proves_merge_despite_empty_pull_requests(authority, candidate):
    api = EvidenceApi(authority)
    pr = handoff.publication(api, candidate, 215)
    runs = handoff.ci_runs(api, candidate, pr)
    assert evaluate_ci(candidate, pr, runs).verdict is Verdict.PASS
    assert all(j.tested_sha == MERGE for j in runs[1].jobs)
    api.log_change = checkout(HEAD)
    with pytest.raises(Reconcile):
        evaluate_ci(candidate, pr, handoff.ci_runs(api, candidate, pr))


@pytest.mark.parametrize(
    "change",
    [
        "scope",
        "rename",
        "truncated",
        "handoff",
        "attempt",
        "contract",
        "gate",
        "status",
        "head",
        "rerun",
    ],
)
def test_api_fail_closed_evidence(authority, candidate, change):
    api = EvidenceApi(authority)
    if change == "scope":
        api.files = [{"filename": "unapproved"}]
    if change == "rename":
        api.files[0]["previous_filename"] = "unapproved"
    if change == "truncated":
        api.pr["changed_files"] = 2
    if change == "handoff":
        api.pr["body"] = "agent says done"
    if change == "attempt":
        api.job_change = {"run_attempt": 2}
    if change == "contract":
        api.blocks[0]["paragraph"]["rich_text"] = []
    if change == "gate":
        api.owner_gate = "Rejected"
    if change == "status":
        api.status = "Done"
    if change == "head":
        api.pr["head"]["sha"] = "d" * 40
    if change == "rerun":
        api.run_rows.append(
            {**api.run_rows[0], "run_attempt": 2, "status": "in_progress"}
        )
    if change == "rerun":
        # Latest attempt's incomplete jobs must never borrow attempt 1 logs.
        with pytest.raises(Reconcile, match="attempt"):
            handoff.ci_runs(api, candidate, handoff.publication(api, candidate, 215))
        return
    with pytest.raises(Reconcile):
        handoff.notion_eligible(api, authority, {"In Progress"})
        pr = handoff.publication(api, candidate, 215)
        evaluate_ci(candidate, pr, handoff.ci_runs(api, candidate, pr))


def test_complete_pagination_required():
    class Truncated(FakeApi):
        def request(self, *args):
            return [{}] * 100

    with pytest.raises(Reconcile, match="pagination"):
        handoff.pages(Truncated(), "github", "/example")


def test_full_locked_handoff_latest_invocation_and_restart(
    tmp_path, monkeypatch, authority, inspection
):
    monkeypatch.setattr(handoff.Path, "home", lambda: tmp_path)
    root = tmp_path / ".local/state/commander-dispatch"
    task = root / authority["task"]
    run = task / authority["invocation"]
    run.mkdir(parents=True, mode=0o700)
    root.chmod(0o700)
    task.chmod(0o700)
    api = EvidenceApi(authority)
    inspection["metadata"]["worktree"] = authority["worktree"]
    monkeypatch.setattr(handoff.dispatch, "inspect", lambda _: inspection)
    monkeypatch.setattr(
        handoff.dispatch,
        "git",
        lambda _, *args: (
            authority["branch"]
            if args[0] == "branch"
            else f"https://github.com/{authority['repository']}.git"
        ),
    )
    monkeypatch.setattr(
        handoff.dispatch, "worktree_evidence", lambda _: {"head": HEAD, "dirty": False}
    )
    assert handoff.run_authorized(authority, run, api) == "READY_FOR_TL_REVIEW"
    assert handoff.run_authorized(authority, run, api) == "READY_FOR_TL_REVIEW"
    with (task / "lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(Reconcile, match="active"):
            handoff.run_authorized(authority, run, api)
    (task / "run-000002").mkdir()
    with pytest.raises(Reconcile, match="latest"):
        handoff.run_authorized(authority, run, api)
    assert len(api.writes) == 3


@pytest.mark.parametrize(
    "mismatch", [None, "slug", "grants", "scope", "github_bot", "notion_bot"]
)
def test_dedicated_authentication_is_pinned_and_least_privilege(
    tmp_path, monkeypatch, mismatch
):
    # Synthetic signing only; no actual key or credential file is read.
    pem = tmp_path / "github-automation-app.pem"
    pem.touch()
    assert not any((parent / ".git").exists() for parent in pem.parents)
    monkeypatch.setattr(handoff, "LIVE_ACTIVATION", True)
    monkeypatch.setattr(handoff, "PEM", pem)
    for key, value in {
        "GITHUB_AUTOMATION_APP_ID": "101",
        "GITHUB_AUTOMATION_INSTALLATION_ID": "102",
        "GITHUB_AUTOMATION_EXPECTED_BOT_ID": "103",
        "GITHUB_AUTOMATION_PEM_PATH": str(pem),
        "NOTION_AUTOMATION_EXPECTED_BOT_ID": "automation-notion",
        "NOTION_AUTOMATION_TOKEN": "synthetic",
    }.items():
        monkeypatch.setenv(key, value)

    class Signed:
        stdout = b"synthetic-signature"

    monkeypatch.setattr(handoff.subprocess, "run", lambda *args, **kwargs: Signed())
    repo = "builacviet/agent-dev-commander"
    seen = []

    def responses(self, service, method, path, token, body=None):
        seen.append((service, method, path, body))
        if path == "/app":
            return {
                "id": 101,
                "slug": "wrong" if mismatch == "slug" else "builacviet-wfc-automation",
            }
        if path.endswith("/installation"):
            return {
                "id": 102,
                "app_id": 101,
                "repository_selection": "selected",
                "account": {"login": "builacviet"},
                "permissions": {
                    **handoff.PERMISSIONS,
                    **({"contents": "write"} if mismatch == "grants" else {}),
                },
            }
        if path.endswith("/access_tokens"):
            assert body == {
                "repositories": ["agent-dev-commander"],
                "permissions": handoff.PERMISSIONS,
            }
            return {
                "token": "synthetic",
                "permissions": handoff.PERMISSIONS,
                "repositories": [
                    {"full_name": "wrong/repo" if mismatch == "scope" else repo}
                ],
            }
        if service == "github":
            return {
                "id": 1 if mismatch == "github_bot" else 103,
                "type": "Bot",
                "login": handoff.BOT,
            }
        return {
            "id": "wrong" if mismatch == "notion_bot" else "automation-notion",
            "type": "bot",
            "name": "AW Automation",
        }

    monkeypatch.setattr(handoff.Automation, "_json", responses)
    if mismatch:
        with pytest.raises(Reconcile):
            handoff.Automation(repo)
    else:
        api = handoff.Automation(repo)
        assert api.github_bot_id == 103 and api.notion_bot_id == "automation-notion"
        assert len(seen) == 5


@pytest.mark.parametrize(
    "service,method,path,body",
    [
        ("github", "PATCH", "/repos/builacviet/agent-dev-commander/pulls/1", {}),
        ("github", "POST", "/repos/other/repo/issues/1/comments", {"body": "notice"}),
        ("notion", "PATCH", "/pages/" + "1" * 32, {"properties": {"Owner Gate": {}}}),
        (
            "notion",
            "PATCH",
            "/pages/" + "1" * 32,
            {"properties": {"Status": {"status": {"name": "Done"}}}},
        ),
        ("notion", "POST", "/pages", {}),
    ],
)
def test_effect_allowlist_blocks_scope_approval_merge_and_source(
    monkeypatch, service, method, path, body
):
    monkeypatch.setattr(handoff, "LIVE_ACTIVATION", True)
    api = object.__new__(handoff.Automation)
    api.repository = "builacviet/agent-dev-commander"
    monkeypatch.setattr(
        api, "_json", lambda *args: pytest.fail("forbidden effect reached transport")
    )
    with pytest.raises(Reconcile, match="allowlist"):
        api.request(service, method, path, body)


def test_job_log_redirect_never_forwards_authorization(monkeypatch):
    import io
    import urllib.error

    api = object.__new__(handoff.Automation)
    api.repository = "builacviet/agent-dev-commander"
    api.github_token = "synthetic"
    api.deadline = handoff.time.monotonic() + 45
    calls = []

    class Http:
        def open(self, req, timeout):
            calls.append(req)
            if len(calls) == 1:
                raise urllib.error.HTTPError(
                    req.full_url,
                    302,
                    "redirect",
                    {"Location": "https://example.blob.core.windows.net/job"},
                    None,
                )
            assert req.get_header("Authorization") is None
            return io.BytesIO(checkout(HEAD).encode())

    api.http = Http()
    assert handoff.tested_checkout(api.job_log(api.repository, 1), HEAD, None) == HEAD
    assert len(calls) == 2
    api.deadline = 0
    with pytest.raises(Reconcile, match="expired"):
        api.job_log(api.repository, 1)
