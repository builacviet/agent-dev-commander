"""Offline CI adapter regressions with sanitized #34 provider shapes.

Historical IDs, commit parents and log sequence come from the TL supplement.
Open PR/task/invocation, verified handoff and event proofs are explicitly
synthetic. Historical REST has no exact action and is never claimed as PASS.
"""

import copy
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from commander.application.ci_handoff.evidence import (
    Binding,
    Declaration,
    EvidenceUnavailable,
    HandoffRequest,
    InvalidInput,
    Invocation,
    LocalHandoff,
    Outcome,
    Publication,
    State,
    TransientReadError,
)
from commander.application.ci_handoff.policy import decide
from commander.application.ci_handoff.polling import PollHandoff
from commander.infrastructure.ci_handoff import ReadBudget, ReadResponse
from commander.infrastructure.ci_handoff.github import (
    GitHubEvidenceReader,
    RunEventProof,
    WorkflowTrust,
    checkout,
)
from commander.infrastructure.ci_handoff.notion import NotionTaskReader, contract_digest
from commander.infrastructure.ci_handoff.reader import EvidenceReader
from commander.infrastructure.ci_handoff.registry import RegistryReader

REPO = "builacviet/agent-dev-commander"
ROOT = f"/repos/{REPO}"
HEAD = "52c55ac2c81bb2613d453bb4ce2a6ec3a9e1db5b"
BASE = "8f55f2e607e225b30e375f53212dd08ed6071cfc"
MERGE = "276dd513fa9e2c5a8dad9fa48346a9fa59e4b69a"
OTHER = "d" * 40
RUN = 47370661023
WORKFLOW_ID = 434761185
# The supplement omits the final character; verified from the exact #34 Git
# object and unchanged checked-out workflow via git rev-parse/hash-object.
BLOB = "8cee622ed51c058383360087e26a99c28ebaf5b6"
WORKFLOW = ".github/workflows/ci.yml"
PAGE = "42cf9201-4abd-81d5-a3c8-f3ee50875223"
HEADING = "Current Execution Contract — PERF-05B r1 (Approved)"
LOG = (
    "[command]/usr/bin/git checkout --progress --force refs/remotes/pull/34/merge\n"
    "[command]/usr/bin/git log -1 --format=%H\n"
    f"{MERGE}\nTested SHA: {MERGE}\n"
).encode()


class Clock:
    value = 100.0

    def now(self):
        return self.value

    def sleep(self, seconds):
        self.value += seconds


class Client:
    """Fake GET only; an unknown resource fails the test, never uses a network."""

    def __init__(self, clock):
        self.clock, self.routes, self.calls = clock, {}, []
        self.delay = 0.01

    def read(self, resource, *, timeout, max_bytes):
        self.calls.append((resource, timeout, max_bytes, self.clock.value))
        assert 0 < timeout <= 15
        self.clock.value += self.delay
        value = self.routes[resource]
        if callable(value):
            value = value()
        if isinstance(value, Exception):
            raise value
        if isinstance(value, ReadResponse):
            return value
        return ReadResponse(
            200, value if isinstance(value, bytes) else json.dumps(value).encode()
        )


class Events:
    def __init__(self, proof):
        self.proof = proof
        self.calls = []

    def read(self, request, run_id, attempt, jobs, *, timeout):
        self.calls.append((run_id, attempt, timeout))
        return self.proof


class Verified:
    def __init__(self, evidence):
        self.evidence = evidence

    def read(self, request, *, budget):
        assert 0 < budget.remaining() <= 15
        return self.evidence


def write_json(path, data):
    path.write_text(json.dumps(data))


@pytest.fixture
def setup(tmp_path):
    clock = Clock()
    github, notion = Client(clock), Client(clock)
    binding = Binding("PERF-05B", REPO, "codex/perf-05a", "session-1", "run-000001")
    request = HandoffRequest(binding, 34, HEAD, BASE)
    run_dir = tmp_path / binding.task / binding.invocation
    run_dir.mkdir(parents=True)
    write_json(
        run_dir / "invocation.json",
        {
            "task": binding.task,
            "repository": REPO,
            "branch": binding.branch,
            "base": BASE,
            "invocation": binding.invocation,
        },
    )
    write_json(
        run_dir / "outcome.json",
        {
            "exit_code": 0,
            "worktree_after": {"head": HEAD, "dirty": False},
        },
    )
    (run_dir / "events.jsonl").write_text(
        '{"type":"thread.started","thread_id":"session-1"}\n'
        '{"type":"turn.started"}\n{"type":"turn.completed"}\n'
    )
    pr = {
        "number": 34,
        "state": "open",
        "merged": False,
        "head": {"ref": binding.branch, "sha": HEAD, "repo": {"full_name": REPO}},
        "base": {"ref": "main", "sha": BASE, "repo": {"full_name": REPO}},
    }
    run = {
        "id": RUN,
        "run_number": 123,
        "run_attempt": 1,
        "workflow_id": WORKFLOW_ID,
        "path": WORKFLOW,
        "event": "pull_request",
        "status": "completed",
        "conclusion": "success",
        "pull_requests": [],
        "repository": {"full_name": REPO},
        "head_sha": HEAD,
        "head_branch": binding.branch,
    }
    jobs = [
        {
            "id": identity,
            "name": name,
            "run_id": RUN,
            "run_attempt": 1,
            "status": "completed",
            "conclusion": "success",
        }
        for identity, name in (
            (145172347368, "Commander image smoke"),
            (145172347881, "Commander checks"),
        )
    ]
    inventory_url = f"{ROOT}/actions/workflows/{WORKFLOW_ID}/runs?event=pull_request&head_sha={HEAD}&per_page=100&page=1"
    jobs_url = f"{ROOT}/actions/runs/{RUN}/attempts/1/jobs?per_page=100&page=1"
    github.routes.update(
        {
            f"{ROOT}/pulls/34": pr,
            f"{ROOT}/git/ref/heads/main": {
                "ref": "refs/heads/main",
                "object": {"sha": BASE},
            },
            f"{ROOT}/actions/workflows/{WORKFLOW_ID}": {
                "id": WORKFLOW_ID,
                "path": WORKFLOW,
                "state": "active",
            },
            f"{ROOT}/contents/{WORKFLOW}?ref={HEAD}": {
                "path": WORKFLOW,
                "sha": BLOB,
                "type": "file",
            },
            inventory_url: {"total_count": 1, "workflow_runs": [run]},
            jobs_url: {"total_count": 2, "jobs": jobs},
            f"{ROOT}/git/commits/{MERGE}": {
                "sha": MERGE,
                "parents": [{"sha": BASE}, {"sha": HEAD}],
            },
        }
    )
    for sha in (BASE, MERGE):
        github.routes[f"{ROOT}/contents/{WORKFLOW}?ref={sha}"] = dict(
            github.routes[f"{ROOT}/contents/{WORKFLOW}?ref={HEAD}"]
        )
    for job in jobs:
        github.routes[f"{ROOT}/actions/jobs/{job['id']}/logs"] = LOG
    properties = {
        "Task ID": {"rich_text": [{"plain_text": binding.task}]},
        "Owner Gate": {"select": {"name": "Approved"}},
        "Status": {"status": {"name": "In Progress"}},
    }
    page = {"id": PAGE, "properties": properties, "archived": False, "in_trash": False}
    blocks = [
        {
            "id": "00000000-0000-0000-0000-000000000001",
            "type": "heading_2",
            "heading_2": {"rich_text": [{"plain_text": HEADING}]},
            "has_children": False,
        }
    ]
    blocks_url = f"/v1/blocks/{PAGE}/children?page_size=100"
    notion.routes[f"/v1/pages/{PAGE}"] = page
    notion.routes[blocks_url] = {
        "results": blocks,
        "has_more": False,
        "next_cursor": None,
    }
    events = Events(
        RunEventProof(RUN, 1, REPO, 34, HEAD, BASE, "pull_request", "synchronize")
    )
    verified = Verified(
        (
            Invocation(binding, binding, True, State.SUCCESS, 0),
            LocalHandoff(
                binding, HEAD, True, True, Declaration.COMPLETE, Declaration.COMPLETE
            ),
            Publication(binding, 34, HEAD, True),
        )
    )
    task_reader = NotionTaskReader(
        notion,
        PAGE,
        revision_heading=HEADING,
        approved_digest=contract_digest(blocks),
        eligible_statuses=frozenset({"In Progress"}),
    )
    reader = EvidenceReader(
        GitHubEvidenceReader(github, WorkflowTrust(WORKFLOW_ID, BLOB), events),
        task_reader,
        RegistryReader(tmp_path),
        verified,
        clock.now,
    )
    return SimpleNamespace(**locals())


def read(s):
    return s.reader.read(s.request, timeout=15)


def outcome(s):
    return decide(s.request, read(s)).outcome


def test_complete_explicitly_synthetic_evidence_reaches_core_pass(setup):
    s = setup
    snapshot = read(s)
    decision = decide(s.request, snapshot)
    assert (
        decision.outcome,
        decision.run_id,
        decision.attempt,
        decision.tested_merge,
    ) == (Outcome.PASS, RUN, 1, MERGE)
    assert snapshot.runs[0].merge_parents == (BASE, HEAD)
    assert {job.checkout_ref for job in snapshot.runs[0].jobs} == {"refs/pull/34/merge"}
    assert not any(path.name == "lock" for path in s.tmp_path.rglob("*"))
    calls = s.github.calls + s.notion.calls
    for _, timeout, limit, started in calls:
        assert timeout <= 115 - started + 1e-9
        assert limit <= 1024 * 1024
    assert min(call[1] for call in calls) < max(call[1] for call in calls)


def test_actual_historical_shape_does_not_invent_action_or_pr_association(setup):
    s = setup
    s.events.proof = None
    snapshot = read(s)
    run = snapshot.runs[0]
    assert run.tested_merge == MERGE and run.merge_parents == (BASE, HEAD)
    assert run.action == "" and run.pr == 0
    assert decide(s.request, snapshot).outcome is Outcome.RECONCILE
    s.pr.update(state="closed", merged=True)
    assert outcome(s) is Outcome.RECONCILE


@pytest.mark.parametrize(
    "field,value",
    [
        ("repository", "other/repo"),
        ("pr", 35),
        ("head", OTHER),
        ("base", OTHER),
        ("event", "push"),
        ("action", ""),
        ("action", "ready_for_review"),
    ],
)
def test_event_proof_is_not_interchangeable(setup, field, value):
    setup.events.proof = replace(setup.events.proof, **{field: value})
    assert outcome(setup) is Outcome.RECONCILE


@pytest.mark.parametrize("field,value", [("run_id", RUN + 1), ("attempt", 2)])
def test_event_proof_attempt_must_match(setup, field, value):
    setup.events.proof = replace(setup.events.proof, **{field: value})
    with pytest.raises(EvidenceUnavailable):
        read(setup)


def test_boolean_attempt_is_not_verified_identity(setup):
    setup.events.proof = replace(setup.events.proof, attempt=True)
    with pytest.raises(EvidenceUnavailable):
        read(setup)


@pytest.mark.parametrize(
    "mutation", ["pending", "failure", "cancelled", "missing-jobs"]
)
def test_pending_failure_cancelled_and_missing_jobs(setup, mutation):
    s = setup
    expected = Outcome.RECONCILE
    if mutation == "pending":
        s.run.update(status="in_progress", conclusion=None)
        for job in s.jobs:
            job.update(status="queued", conclusion=None)
        expected = Outcome.PENDING
    elif mutation == "failure":
        s.run["conclusion"] = s.jobs[0]["conclusion"] = "failure"
        expected = Outcome.FAIL
    elif mutation == "cancelled":
        s.run["conclusion"] = "cancelled"
    else:
        s.github.routes[s.jobs_url] = {"total_count": 0, "jobs": []}
        expected = Outcome.RECONCILE  # terminal run without merge proof
    assert outcome(s) is expected


def test_no_runs_is_pending_only_with_complete_local_evidence(setup):
    s = setup
    s.github.routes[s.inventory_url] = {"total_count": 0, "workflow_runs": []}
    assert outcome(s) is Outcome.PENDING
    s.verified.evidence = None
    assert outcome(s) is Outcome.RECONCILE


@pytest.mark.parametrize(
    "target,field,value",
    [
        ("head", "sha", OTHER),
        ("head", "ref", "codex/other"),
        ("base", "ref", "other"),
        ("pr", "number", 35),
        ("pr", "merged", True),
        ("pr", "state", "closed"),
    ],
)
def test_current_pr_binding_must_match(setup, target, field, value):
    target = setup.pr if target == "pr" else setup.pr[target]
    target[field] = value
    assert outcome(setup) is Outcome.RECONCILE


def test_fresh_main_not_pr_record_base_controls_freshness(setup):
    s = setup
    s.pr["base"]["sha"] = OTHER
    assert outcome(s) is Outcome.PASS
    s.github.routes[f"{ROOT}/git/ref/heads/main"]["object"]["sha"] = OTHER
    assert outcome(s) is Outcome.RECONCILE


@pytest.mark.parametrize(
    "field,value",
    [
        ("run_attempt", 2),
        ("run_id", RUN + 1),
        ("run_attempt", True),
    ],
)
def test_jobs_must_belong_to_exact_attempt(setup, field, value):
    setup.jobs[0][field] = value
    with pytest.raises(EvidenceUnavailable):
        read(setup)


@pytest.mark.parametrize(
    "mutation",
    [
        "duplicate-id",
        "duplicate-name",
        "wrong-name",
        "wrong-checkout",
        "wrong-parents",
        "wrong-commit",
    ],
)
def test_each_required_job_and_merge_provenance_is_required(setup, mutation):
    s = setup
    if mutation == "duplicate-id":
        s.jobs[1]["id"] = s.jobs[0]["id"]
    elif mutation == "duplicate-name":
        s.jobs[1]["name"] = s.jobs[0]["name"]
    elif mutation == "wrong-name":
        s.jobs[1]["name"] = "Optional checks"
    elif mutation == "wrong-checkout":
        s.github.routes[f"{ROOT}/actions/jobs/{s.jobs[0]['id']}/logs"] = LOG.replace(
            MERGE.encode(), OTHER.encode()
        )
    elif mutation == "wrong-parents":
        s.github.routes[f"{ROOT}/git/commits/{MERGE}"]["parents"].reverse()
    else:
        s.github.routes[f"{ROOT}/git/commits/{MERGE}"]["sha"] = OTHER
    try:
        assert outcome(s) is not Outcome.PASS
    except EvidenceUnavailable:
        assert mutation in ("duplicate-id", "wrong-commit")


@pytest.mark.parametrize(
    "log",
    [
        LOG.replace(b"pull/34/merge", b"pull/35/merge"),
        LOG + LOG,
        LOG.replace(b"Tested SHA: " + MERGE.encode(), b"Tested SHA: " + OTHER.encode()),
        LOG.replace(b"[command]/usr/bin/git log -1 --format=%H\n", b""),
        LOG.split(b"Tested SHA:")[0],
        b"green badge",
        b"\xff",
        (f"Tested SHA: {MERGE}\n".encode() + LOG.split(b"Tested SHA:")[0]),
    ],
)
def test_ambiguous_malformed_or_truncated_log_cannot_pass(setup, log):
    s = setup
    s.github.routes[f"{ROOT}/actions/jobs/{s.jobs[0]['id']}/logs"] = log
    try:
        assert outcome(s) is Outcome.RECONCILE
    except EvidenceUnavailable:
        assert log == b"\xff"


def test_timestamped_actual_checkout_sequence():
    timestamped = b"".join(
        b"2026-12-05T01:02:03.123Z " + line + b"\n" for line in LOG.splitlines()
    )
    assert checkout(timestamped, 34) == (MERGE, "refs/pull/34/merge")


@pytest.mark.parametrize(
    "endpoint,mutation",
    [
        ("inventory", "partial"),
        ("jobs", "partial"),
        ("inventory", "duplicate"),
        ("inventory", "too-many"),
        ("inventory", "changed-count"),
    ],
)
def test_partial_or_ambiguous_github_inventory_is_not_complete(
    setup, endpoint, mutation
):
    s = setup
    key = s.inventory_url if endpoint == "inventory" else s.jobs_url
    raw = s.github.routes[key]
    collection = "workflow_runs" if endpoint == "inventory" else "jobs"
    if mutation == "partial":
        raw["total_count"] += 1
    elif mutation == "duplicate":
        raw[collection] *= 2
        raw["total_count"] = 2
    elif mutation == "too-many":
        raw["total_count"] = 1001
    else:
        raw[collection] = [
            dict(s.run, id=RUN + i, run_number=123 + i) for i in range(100)
        ]
        raw["total_count"] = 101
        s.github.routes[key.replace("page=1", "page=2")] = {
            "total_count": 102,
            collection: [dict(s.run, id=RUN + 100)],
        }
    with pytest.raises(EvidenceUnavailable):
        read(s)


def test_complete_multpage_run_inventory_retains_latest_pending_attempt(setup):
    s = setup
    # Test pagination independently, then adapter selection with two actual-shaped runs.
    rows = [dict(s.run, id=RUN + i, run_number=123 + i) for i in range(101)]
    resource = f"{ROOT}/inventory"
    s.github.routes[resource + "?per_page=100&page=1"] = {
        "total_count": 101,
        "workflow_runs": rows[:100],
    }
    s.github.routes[resource + "?per_page=100&page=2"] = {
        "total_count": 101,
        "workflow_runs": rows[100:],
    }
    assert (
        len(
            s.reader.github._pages(
                resource, "workflow_runs", ReadBudget(15, s.clock.now)
            )
        )
        == 101
    )
    newer = dict(
        s.run,
        id=RUN + 1,
        run_number=124,
        run_attempt=2,
        status="queued",
        conclusion=None,
    )
    s.github.routes[s.inventory_url] = {
        "total_count": 2,
        "workflow_runs": [s.run, newer],
    }
    s.github.routes[
        f"{ROOT}/actions/runs/{RUN + 1}/attempts/2/jobs?per_page=100&page=1"
    ] = {"total_count": 0, "jobs": []}
    old = s.events.read
    s.events.read = lambda request, run_id, attempt, jobs, **kw: replace(
        old(request, run_id, attempt, jobs, **kw), run_id=run_id, attempt=attempt
    )
    result = decide(s.request, read(s))
    assert (result.outcome, result.run_id, result.attempt) == (
        Outcome.PENDING,
        RUN + 1,
        2,
    )
    newer.update(status="completed", conclusion="cancelled")
    assert outcome(s) is Outcome.RECONCILE


@pytest.mark.parametrize("change", ["run", "pr", "main", "registry", "notion"])
def test_changes_during_observation_cannot_pass(setup, change):
    s = setup
    original = s.github.routes[s.inventory_url]
    calls = 0

    def changing():
        nonlocal calls
        calls += 1
        result = copy.deepcopy(original)
        if calls == 2:
            if change == "run":
                result["workflow_runs"][0]["run_attempt"] = 2
            elif change == "pr":
                s.pr["head"]["sha"] = OTHER
            elif change == "main":
                s.github.routes[f"{ROOT}/git/ref/heads/main"]["object"]["sha"] = OTHER
            elif change == "registry":
                (s.run_dir.parent / "run-000002").mkdir()
            else:
                s.page["properties"]["Owner Gate"]["select"]["name"] = "Pending"
        return result

    s.github.routes[s.inventory_url] = changing
    if change == "notion":
        assert outcome(s) is Outcome.RECONCILE
    else:
        with pytest.raises(EvidenceUnavailable):
            read(s)


@pytest.mark.parametrize(
    "field,value",
    [
        ("workflow_id", WORKFLOW_ID + 1),
        ("path", "other.yml"),
        ("event", "push"),
        ("repository", {"full_name": "other/repo"}),
        ("head_sha", OTHER),
        ("head_branch", "codex/other"),
        (
            "pull_requests",
            [{"number": 35, "head": {"sha": HEAD}, "base": {"sha": BASE}}],
        ),
    ],
)
def test_wrong_run_inventory_provenance_rejected(setup, field, value):
    setup.run[field] = value
    with pytest.raises(EvidenceUnavailable):
        read(setup)


@pytest.mark.parametrize("change", ["workflow-id", "workflow-path", "blob", "inactive"])
def test_workflow_must_match_approved_trust_pin(setup, change):
    s = setup
    workflow = s.github.routes[f"{ROOT}/actions/workflows/{WORKFLOW_ID}"]
    if change == "workflow-id":
        workflow["id"] += 1
    elif change == "workflow-path":
        workflow["path"] = "other.yml"
    elif change == "inactive":
        workflow["state"] = "disabled_manually"
    else:
        s.github.routes[f"{ROOT}/contents/{WORKFLOW}?ref={HEAD}"]["sha"] = OTHER
    assert outcome(s) is Outcome.RECONCILE


@pytest.mark.parametrize(
    "change",
    ["task", "approval", "status", "revision", "contract", "archived", "trash", "page"],
)
def test_changed_or_ineligible_notion_contract_cannot_authorize(setup, change):
    s = setup
    props = s.page["properties"]
    if change == "task":
        props["Task ID"]["rich_text"][0]["plain_text"] = "other"
    elif change == "approval":
        props["Owner Gate"]["select"]["name"] = "Pending"
    elif change == "status":
        props["Status"]["status"]["name"] = "Done"
    elif change == "revision":
        s.blocks[0]["heading_2"]["rich_text"][0]["plain_text"] = HEADING.replace(
            "r1", "r2"
        )
    elif change == "contract":
        s.blocks[0]["unexpected"] = "changed"
    elif change == "archived":
        s.page["archived"] = True
    elif change == "trash":
        s.page["in_trash"] = True
    else:
        s.page["id"] = "0" * 32
        with pytest.raises(EvidenceUnavailable):
            read(s)
        return
    assert outcome(s) is Outcome.RECONCILE


def test_complete_notion_pagination_and_children_are_pinned(setup):
    s = setup
    child_id = "00000000-0000-0000-0000-000000000002"
    child = {
        "id": child_id,
        "type": "paragraph",
        "paragraph": {"rich_text": []},
        "has_children": False,
    }
    s.blocks[0]["has_children"] = True
    s.notion.routes[f"/v1/blocks/{s.blocks[0]['id']}/children?page_size=100"] = {
        "results": [child],
        "has_more": False,
        "next_cursor": None,
    }
    second = dict(child, id="00000000-0000-0000-0000-000000000003")
    s.notion.routes[s.blocks_url].update(has_more=True, next_cursor="next cursor")
    s.notion.routes[s.blocks_url + "&start_cursor=next+cursor"] = {
        "results": [second],
        "has_more": False,
        "next_cursor": None,
    }
    tree = [dict(s.blocks[0], children=[child]), second]
    s.task_reader.digest = contract_digest(tree)
    assert outcome(s) is Outcome.PASS
    child["paragraph"]["rich_text"] = [{"plain_text": "new instructions"}]
    assert outcome(s) is Outcome.RECONCILE


@pytest.fixture
def decision_history():
    return {
        "id": "00000000-0000-0000-0000-000000000010",
        "type": "child_page",
        "child_page": {"title": "Decision History"},
        "has_children": True,
        "last_edited_time": "2026-12-04T00:00:00.000Z",
    }


def test_decision_history_does_not_require_reads_or_change_current_pin(
    setup, decision_history
):
    s = setup
    history = dict(
        decision_history,
        children=[
            {
                "type": "paragraph",
                "paragraph": {"rich_text": [{"plain_text": "Superseded r0"}]},
            }
        ],
    )
    # A trusted pin creator may have preloaded history, while the reader only
    # receives its link. Both must project the same current contract.
    approved_pin = contract_digest([*s.blocks, history])
    assert approved_pin == s.task_reader.digest
    s.blocks.append(decision_history)
    assert outcome(s) is Outcome.PASS

    history["children"][0]["paragraph"]["rich_text"][0]["plain_text"] = (
        "Historical correction"
    )
    history["last_edited_time"] = decision_history["last_edited_time"] = (
        "2026-12-05T00:00:00.000Z"
    )
    assert contract_digest([s.blocks[0], history]) == approved_pin
    assert outcome(s) is Outcome.PASS
    # No child-page route is installed: an attempted history GET would fail.
    assert {call[0] for call in s.notion.calls} == {f"/v1/pages/{PAGE}", s.blocks_url}

    s.blocks[0]["heading_2"]["rich_text"][0]["plain_text"] += (
        " changed current authority"
    )
    assert outcome(s) is Outcome.RECONCILE


def test_history_on_later_page_preserves_complete_current_contract_pagination(
    setup, decision_history
):
    s = setup
    current = {
        "id": "00000000-0000-0000-0000-000000000011",
        "type": "paragraph",
        "paragraph": {"rich_text": [{"plain_text": "Current AC"}]},
        "has_children": False,
    }
    s.notion.routes[s.blocks_url].update(has_more=True, next_cursor="next")
    next_page = {
        "results": [decision_history, current],
        "has_more": False,
        "next_cursor": None,
    }
    s.notion.routes[s.blocks_url + "&start_cursor=next"] = next_page
    s.task_reader.digest = contract_digest([*s.blocks, decision_history, current])
    assert outcome(s) is Outcome.PASS
    current["paragraph"]["rich_text"][0]["plain_text"] = "Changed current AC"
    assert outcome(s) is Outcome.RECONCILE
    next_page.update(has_more=True)  # Cannot accept partial pages after a history link.
    with pytest.raises(EvidenceUnavailable):
        read(s)


def test_nested_history_is_excluded_but_ordinary_children_remain_authority(
    setup, decision_history
):
    s = setup
    current = {
        "id": "00000000-0000-0000-0000-000000000011",
        "type": "paragraph",
        "paragraph": {"rich_text": [{"plain_text": "Current nested constraint"}]},
        "has_children": False,
    }
    s.blocks[0]["has_children"] = True
    s.notion.routes[f"/v1/blocks/{s.blocks[0]['id']}/children?page_size=100"] = {
        "results": [decision_history, current],
        "has_more": False,
        "next_cursor": None,
    }
    expanded_history = dict(
        decision_history, children=[{"type": "paragraph", "old": "decision"}]
    )
    s.task_reader.digest = contract_digest(
        [dict(s.blocks[0], children=[expanded_history, current])]
    )
    assert outcome(s) is Outcome.PASS
    current["paragraph"]["rich_text"][0]["plain_text"] = (
        "Changed current nested constraint"
    )
    assert outcome(s) is Outcome.RECONCILE


@pytest.mark.parametrize("change", ["has_children", "id"])
def test_history_reference_still_requires_valid_immediate_block_metadata(
    setup, decision_history, change
):
    s = setup
    decision_history[change] = "malformed"
    s.blocks.append(decision_history)
    with pytest.raises(EvidenceUnavailable):
        read(s)


@pytest.mark.parametrize(
    "change",
    ["missing-cursor", "repeated-cursor", "incomplete", "duplicate-block", "children"],
)
def test_incomplete_notion_pagination_is_not_approval(setup, change):
    s = setup
    raw = s.notion.routes[s.blocks_url]
    if change == "missing-cursor":
        raw["has_more"] = True
    elif change == "repeated-cursor":
        raw.update(has_more=True, next_cursor="cursor")
        s.notion.routes[s.blocks_url + "&start_cursor=cursor"] = dict(
            raw, results=[dict(s.blocks[0], id="00000000-0000-0000-0000-000000000002")]
        )
    elif change == "incomplete":
        del raw["has_more"]
    elif change == "duplicate-block":
        s.blocks.append(s.blocks[0])
    else:
        del s.blocks[0]["has_children"]
    with pytest.raises(EvidenceUnavailable):
        read(s)


@pytest.mark.parametrize(
    "change",
    [
        "missing",
        "authorization",
        "latest",
        "invocation",
        "acceptance",
        "checks",
        "incomplete",
        "publication",
        "binding",
    ],
)
def test_verified_sources_are_required_independently_of_exit_zero(setup, change):
    s = setup
    inv, local, publication = s.verified.evidence
    if change == "missing":
        s.verified.evidence = None
    else:
        if change == "authorization":
            inv = replace(inv, authorization_current=False)
        elif change == "latest":
            inv = replace(
                inv, latest_authorized=replace(inv.binding, invocation="run-000002")
            )
        elif change == "invocation":
            inv = replace(inv, terminal=State.FAILURE)
        elif change == "acceptance":
            local = replace(local, self_review=Declaration.INCOMPLETE)
        elif change == "checks":
            local = replace(local, checks=Declaration.FAILED)
        elif change == "incomplete":
            local = replace(local, complete=False)
        elif change == "publication":
            publication = replace(publication, confirmed=False)
        else:
            publication = replace(
                publication, binding=replace(publication.binding, session="other")
            )
        s.verified.evidence = inv, local, publication
    assert outcome(s) is Outcome.RECONCILE


@pytest.mark.parametrize(
    "change",
    [
        "newer",
        "dirty",
        "head",
        "failed",
        "session",
        "metadata-binding",
        "metadata-base",
        "truncated",
        "duplicate-terminal",
        "missing",
        "symlink",
        "oversize",
    ],
)
def test_registry_never_manufactures_local_acceptance(setup, change):
    s = setup
    if change == "newer":
        (s.run_dir.parent / "run-000002").mkdir()
    elif change in ("dirty", "head", "failed"):
        path = s.run_dir / "outcome.json"
        data = json.loads(path.read_text())
        if change == "dirty":
            data["worktree_after"]["dirty"] = True
        elif change == "head":
            data["worktree_after"]["head"] = OTHER
        else:
            data["exit_code"] = 1
        write_json(path, data)
    elif change.startswith("metadata"):
        path = s.run_dir / "invocation.json"
        data = json.loads(path.read_text())
        data["branch" if change == "metadata-binding" else "base"] = OTHER
        write_json(path, data)
    elif change == "session":
        path = s.run_dir / "events.jsonl"
        path.write_text(path.read_text().replace("session-1", "other"))
    elif change in ("truncated", "duplicate-terminal"):
        path = s.run_dir / "events.jsonl"
        path.write_text(
            path.read_text().rstrip()
            if change == "truncated"
            else path.read_text() + '{"type":"turn.completed"}\n'
        )
    elif change == "missing":
        (s.run_dir / "outcome.json").unlink()
    elif change == "symlink":
        path = s.run_dir / "outcome.json"
        alternate = s.tmp_path / "alternate.json"
        path.rename(alternate)
        path.symlink_to(alternate)
    else:
        (s.run_dir / "events.jsonl").write_bytes(b"x" * (1024 * 1024 + 1))
    if change in ("metadata-base", "truncated", "missing", "symlink", "oversize"):
        with pytest.raises(EvidenceUnavailable):
            read(s)
    else:
        assert outcome(s) is Outcome.RECONCILE


@pytest.mark.parametrize(
    "status,error",
    [
        (429, TransientReadError),
        (503, TransientReadError),
        (401, EvidenceUnavailable),
        (404, EvidenceUnavailable),
    ],
)
def test_provider_errors_are_sanitized_and_not_retried(setup, status, error):
    s = setup
    s.github.routes[f"{ROOT}/pulls/34"] = ReadResponse(status, b"private secret")
    with pytest.raises(error) as caught:
        read(s)
    assert "private" not in str(caught.value)
    assert len(s.github.calls) == 1


@pytest.mark.parametrize(
    "value,error",
    [
        (ReadResponse(200, b"{}", False), EvidenceUnavailable),
        (ReadResponse(200, b"x" * (1024 * 1024 + 1)), EvidenceUnavailable),
        (b'{"number":34,"number":35}', EvidenceUnavailable),
        (b'{"n":NaN}', EvidenceUnavailable),
        (b"\xff", EvidenceUnavailable),
        (TimeoutError("private"), TransientReadError),
        (ConnectionError("private"), TransientReadError),
        (EvidenceUnavailable("private"), EvidenceUnavailable),
    ],
)
def test_incomplete_malformed_and_unavailable_responses_fail_closed(
    setup, value, error
):
    setup.github.routes[f"{ROOT}/pulls/34"] = value
    with pytest.raises(error) as caught:
        read(setup)
    assert "private" not in str(caught.value)


def test_observation_deadline_rejects_late_pass_and_caps_every_request(setup):
    s = setup
    s.github.delay = 1
    with pytest.raises(TransientReadError):
        s.reader.read(s.request, timeout=2)
    assert len(s.github.calls) == 2
    assert s.github.calls[1][1] < 1


@pytest.mark.parametrize("timeout", [0, -1, 16, True, float("nan"), float("inf")])
def test_invalid_timeout_has_no_read_effect(setup, timeout):
    with pytest.raises(InvalidInput):
        setup.reader.read(setup.request, timeout=timeout)
    assert setup.github.calls == setup.notion.calls == []


def test_invalid_binding_rejected_before_registry_or_provider_read(setup):
    s = setup
    with pytest.raises(InvalidInput):
        s.reader.read(
            replace(s.request, binding=replace(s.binding, task="../escape")), timeout=15
        )
    assert not s.github.calls and not s.notion.calls


def test_read_and_total_byte_budgets_are_finite(setup):
    s = setup
    s.github.routes["/test"] = b"x" * (1024 * 1024)
    budget = ReadBudget(15, s.clock.now)
    for _ in range(8):
        budget.get(s.github, "/test")
    with pytest.raises(EvidenceUnavailable, match="byte limit"):
        budget.get(s.github, "/test")
    s.github.routes["/test"] = b""
    budget = ReadBudget(15, s.clock.now)
    for _ in range(80):
        budget.get(s.github, "/test")
    with pytest.raises(EvidenceUnavailable, match="request limit"):
        budget.get(s.github, "/test")


def test_reader_integrates_with_bounded_polling_without_live_effects(setup):
    s = setup
    assert (
        PollHandoff(s.reader, s.clock.now, s.clock.sleep).execute(s.request).outcome
        is Outcome.PASS
    )
    s.verified.evidence = None
    assert (
        PollHandoff(s.reader, s.clock.now, s.clock.sleep).execute(s.request).outcome
        is Outcome.RECONCILE
    )


@pytest.mark.parametrize("bad", [(), [], (None, None, None), (False, False, False)])
def test_malformed_verified_source_is_unavailable(setup, bad):
    setup.verified.evidence = bad
    with pytest.raises(EvidenceUnavailable):
        read(setup)


def test_pins_are_validated_before_provider_reads(setup):
    s = setup
    with pytest.raises(ValueError):
        NotionTaskReader(
            s.notion,
            PAGE,
            revision_heading=HEADING,
            approved_digest=s.task_reader.digest,
            eligible_statuses="In Progress",
        )
    with pytest.raises(EvidenceUnavailable):
        GitHubEvidenceReader(s.github, WorkflowTrust(WORKFLOW_ID, BLOB[:-1]), s.events)
    assert not s.github.calls and not s.notion.calls


@pytest.fixture
def marker_setup(setup):
    """Synthetic observation using the actual F1 marker and step schema."""
    from commander.infrastructure.ci_handoff.github import JobLogEventSource

    s = setup
    s.reader.github.events = JobLogEventSource()
    for job in s.jobs:
        job["steps"] = [
            {"number": i, "name": name, "status": "completed", "conclusion": "success"}
            for i, name in enumerate(
                (
                    "Set up job",
                    "Run actions/checkout@v6",
                    "Record CI provenance",
                    "Verify Python offline",
                ),
                1,
            )
        ]
    s.marker = f"CI_PROVENANCE_V1 {REPO} {RUN} 1 34 {HEAD} {BASE} pull_request opened"
    s.marker_log = LOG.replace(b"Tested SHA:", s.marker.encode() + b"\nTested SHA:")
    for job in s.jobs:
        s.github.routes[f"{ROOT}/actions/jobs/{job['id']}/logs"] = s.marker_log
    return s


@pytest.mark.parametrize("action", ["opened", "reopened", "synchronize"])
@pytest.mark.parametrize("failed", [False, True])
def test_real_parser_schema_terminal_and_one_log_read(marker_setup, action, failed):
    s = marker_setup
    for job in s.jobs:
        log = s.marker_log.replace(b" opened", b" " + action.encode())
        # Actual logs echo ANSI shell source as well as timestamped output.
        log = b"\x1b[36;1mprintf 'CI_PROVENANCE_V1 %s ...'\x1b[0m\n" + log
        s.github.routes[f"{ROOT}/actions/jobs/{job['id']}/logs"] = b"".join(
            b"2026-12-05T01:02:03.123Z " + line + b"\n" for line in log.splitlines()
        )
    if failed:
        s.run["conclusion"] = s.jobs[0]["conclusion"] = "failure"
    assert outcome(s) is (Outcome.FAIL if failed else Outcome.PASS)
    paths = [call[0] for call in s.github.calls]
    for job in s.jobs:
        assert paths.count(f"{ROOT}/actions/jobs/{job['id']}/logs") == 1
    for sha in (BASE, HEAD, MERGE):
        assert paths.count(f"{ROOT}/contents/{WORKFLOW}?ref={sha}") == 1
    assert len(paths) < 80


@pytest.mark.parametrize(
    "mutation",
    [
        "missing",
        "duplicate",
        "malformed",
        "source-only",
        "not-adjacent",
        "before-checkout",
        "truncated",
        "wrong-run",
        "wrong-attempt",
        "wrong-pr",
        "wrong-repo",
        "wrong-head",
        "wrong-base",
        "wrong-event",
        "wrong-action",
        "disagree",
        "wrong-checkout",
        "wrong-tested",
        "incomplete-response",
        "unavailable",
    ],
)
def test_real_parser_rejects_unproven_completed_job(marker_setup, mutation):
    s = marker_setup
    log = s.marker_log
    changes = {
        "wrong-run": (str(RUN), str(RUN + 1)),
        "wrong-attempt": (f"{RUN} 1", f"{RUN} 2"),
        "wrong-pr": (" 34 ", " 35 "),
        "wrong-repo": (REPO, "other/repo"),
        "wrong-head": (HEAD, OTHER),
        "wrong-base": (BASE, OTHER),
        "wrong-event": ("pull_request", "push"),
        "wrong-action": ("opened", "ready_for_review"),
        "disagree": ("opened", "synchronize"),
        "wrong-checkout": ("pull/34/merge", "pull/35/merge"),
        "wrong-tested": (f"Tested SHA: {MERGE}", f"Tested SHA: {OTHER}"),
    }
    if mutation in changes:
        old, new = changes[mutation]
        log = log.replace(old.encode(), new.encode())
    elif mutation == "missing":
        log = LOG
    elif mutation == "duplicate":
        log += s.marker.encode() + b"\n"
    elif mutation == "malformed":
        log = log.replace(b"CI_PROVENANCE_V1", b"CI_PROVENANCE_V2")
    elif mutation == "source-only":
        log = log.replace(
            s.marker.encode(), b"\x1b[36;1m" + s.marker.encode() + b"\x1b[0m"
        )
    elif mutation == "not-adjacent":
        log = log.replace(b"\nTested SHA:", b"\nother output\nTested SHA:")
    elif mutation == "before-checkout":
        log = s.marker.encode() + b"\n" + LOG
    elif mutation == "truncated":
        log = log.split(b"Tested SHA:")[0]
    elif mutation == "incomplete-response":
        log = ReadResponse(200, log, complete=False)
    else:
        log = ReadResponse(404, b"")
    s.github.routes[f"{ROOT}/actions/jobs/{s.jobs[0]['id']}/logs"] = log
    with pytest.raises(EvidenceUnavailable):
        read(s)


@pytest.mark.parametrize(
    "mutation", ["missing", "failed", "checkout-failed", "order", "duplicate", "number"]
)
def test_real_parser_requires_successful_early_provenance_step(marker_setup, mutation):
    s = marker_setup
    steps = s.jobs[0]["steps"]
    if mutation == "missing":
        steps.pop(2)
    elif mutation == "failed":
        steps[2]["conclusion"] = "failure"
    elif mutation == "checkout-failed":
        steps[1]["conclusion"] = "failure"
    elif mutation == "order":
        steps[2], steps[3] = steps[3], steps[2]
    elif mutation == "duplicate":
        steps.append(dict(steps[2], number=5))
    else:
        steps[2]["number"] = True
    with pytest.raises(EvidenceUnavailable):
        read(s)


@pytest.mark.parametrize("sha", [BASE, HEAD, MERGE])
def test_exact_immutable_workflows_must_all_match_pin(marker_setup, sha):
    s = marker_setup
    s.github.routes[f"{ROOT}/contents/{WORKFLOW}?ref={sha}"]["sha"] = OTHER
    assert outcome(s) is Outcome.RECONCILE


@pytest.mark.parametrize("partial", [False, True])
def test_real_parser_pending_without_fabricated_proof_then_complete(
    marker_setup, partial
):
    s = marker_setup
    s.run.update(status="in_progress", conclusion=None)
    pending = s.jobs[1:] if partial else s.jobs
    for job in pending:
        job.update(status="queued", conclusion=None)
    first = read(s)
    run = first.runs[0]
    assert run.head == HEAD
    assert (run.pr, run.base, run.action) == (
        (34, BASE, "opened") if partial else (0, "", "")
    )
    assert decide(s.request, first).outcome is Outcome.PENDING
    for job in pending:
        assert not any(
            call[0] == f"{ROOT}/actions/jobs/{job['id']}/logs"
            for call in s.github.calls
        )
    sleeps = []

    def complete(seconds):
        sleeps.append(seconds)
        s.run.update(status="completed", conclusion="success")
        for job in pending:
            job.update(status="completed", conclusion="success")
        s.clock.sleep(seconds)

    result = PollHandoff(s.reader, s.clock.now, complete).execute(s.request)
    assert result.outcome is Outcome.PASS
    assert sleeps == [30]


@pytest.mark.parametrize(
    "mutation", ["missing-job", "pending-job", "missing-marker", "checkout-failed"]
)
def test_terminal_failure_never_uses_incomplete_evidence(marker_setup, mutation):
    s = marker_setup
    s.run["conclusion"] = s.jobs[0]["conclusion"] = "failure"
    if mutation == "missing-job":
        s.jobs.pop()
        s.github.routes[s.jobs_url]["total_count"] = 1
    elif mutation == "pending-job":
        s.jobs[1].update(status="queued", conclusion=None)
    elif mutation == "missing-marker":
        s.github.routes[f"{ROOT}/actions/jobs/{s.jobs[0]['id']}/logs"] = LOG
    else:
        s.jobs[0]["steps"][1]["conclusion"] = "failure"
    try:
        assert outcome(s) is Outcome.RECONCILE
    except EvidenceUnavailable:
        assert mutation in ("missing-marker", "checkout-failed")


def test_tl_sanitized_actual_f1_marker_sequence(marker_setup):
    from commander.infrastructure.ci_handoff.github import (
        CompletedJobEvidence,
        JobLogEventSource,
        JobStep,
    )

    # Exact public F1 sequence supplied in r1; this is not a live observation.
    request = replace(
        marker_setup.request,
        pr=39,
        head="ea4d8c80d726091d1095f3310f73964550ed6c1b",
        base="8d72bd79b3273d256e4a4af78dad36b29b57b34d",
    )
    merge = "c43ad5747b2407c1d41d61ac00444cc0ccb6c144"
    log = (
        "[command]/usr/bin/git checkout --progress --force refs/remotes/pull/39/merge\n"
        "[command]/usr/bin/git log -1 --format=%H\n"
        f"{merge}\n"
        f"CI_PROVENANCE_V1 {REPO} 47480925402 1 39 {request.head} {request.base} pull_request opened\n"
        f"Tested SHA: {merge}\n"
    ).encode()
    steps = tuple(
        JobStep(i, name, State.SUCCESS)
        for i, name in enumerate(
            ("Set up job", "Run actions/checkout@v6", "Record CI provenance"), 1
        )
    )
    jobs = tuple(
        CompletedJobEvidence(identity, 47480925402, 1, name, steps, log)
        for identity, name in (
            (145551404541, "Commander image smoke"),
            (145551404899, "Commander checks"),
        )
    )
    proof = JobLogEventSource().read(request, 47480925402, 1, jobs, timeout=15)
    assert proof == RunEventProof(
        47480925402, 1, REPO, 39, request.head, request.base, "pull_request", "opened"
    )


@pytest.mark.parametrize("change", ["base-blob", "head-blob", "inactive"])
def test_empty_inventory_cannot_hide_known_untrusted_workflow(marker_setup, change):
    s = marker_setup
    s.github.routes[s.inventory_url] = {"total_count": 0, "workflow_runs": []}
    if change == "inactive":
        s.github.routes[f"{ROOT}/actions/workflows/{WORKFLOW_ID}"]["state"] = (
            "disabled_manually"
        )
    else:
        sha = BASE if change == "base-blob" else HEAD
        s.github.routes[f"{ROOT}/contents/{WORKFLOW}?ref={sha}"]["sha"] = OTHER
    with pytest.raises(EvidenceUnavailable, match="incomplete or inconsistent"):
        read(s)
    result = PollHandoff(s.reader, s.clock.now, s.clock.sleep).execute(s.request)
    assert result.outcome is Outcome.UNAVAILABLE
    assert not any("/actions/jobs/" in call[0] for call in s.github.calls)


def test_verified_workflow_with_empty_inventory_remains_pending(marker_setup):
    s = marker_setup
    s.github.routes[s.inventory_url] = {"total_count": 0, "workflow_runs": []}
    snapshot = read(s)
    assert snapshot.runs == ()  # Never manufacture a Run to carry workflow trust.
    assert snapshot.runs_complete
    assert decide(s.request, snapshot).outcome is Outcome.PENDING
