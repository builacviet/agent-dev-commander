"""Offline effect/recovery tests with synthetic identities and provider state."""

import json
import os
from dataclasses import replace
from urllib.parse import parse_qs, urlsplit

import pytest

from commander.application.ci_handoff.effects import (
    CompleteHandoff,
    HandoffEvent,
    ReconciliationRequired,
)
from commander.application.ci_handoff.evidence import (
    Binding,
    Declaration,
    HandoffRequest,
    InvalidInput,
    Invocation,
    Job,
    LocalHandoff,
    Outcome,
    Publication,
    PullRequest,
    Run,
    Snapshot,
    State,
)
from commander.infrastructure.ci_handoff.github_effects import GitHubEffects
from commander.infrastructure.ci_handoff.identity import (
    GitHubIdentity,
    NotionIdentity,
    PermissionProfile,
)
from commander.infrastructure.ci_handoff.journal import FileEffectScope
from commander.infrastructure.ci_handoff.notion import contract_digest
from commander.infrastructure.ci_handoff.notion_effects import NotionEffects
from commander.infrastructure.ci_handoff.transport import (
    GITHUB,
    GitHubEffectClient,
    HttpReply,
    NotionEffectClient,
    NotionReadClient,
)

HEAD, BASE, MERGE = (letter * 40 for letter in "abc")
REPO = "builacviet/agent-dev-commander"
PAGE = "00000000-0000-0000-0000-000000000001"
BOT = "00000000-0000-0000-0000-000000000002"
BLOCK = "00000000-0000-0000-0000-000000000003"
HEADING = "Current Execution Contract — PERF-05D r1 (Approved)"
CONTRACT = [
    {
        "id": BLOCK,
        "type": "heading_2",
        "has_children": False,
        "heading_2": {"rich_text": [{"plain_text": HEADING}]},
    }
]
REVISION = contract_digest(CONTRACT)


def candidate():
    binding = Binding("PERF-05D", REPO, "codex/perf-05d", "session-1", "run-000001")
    request = HandoffRequest(binding, 37, HEAD, BASE)
    run = Run(
        100,
        10,
        1,
        REPO,
        37,
        HEAD,
        BASE,
        ".github/workflows/ci.yml",
        "pull_request",
        "opened",
        True,
        State.SUCCESS,
        MERGE,
        (BASE, HEAD),
        tuple(
            Job(100, 1, key, name, State.SUCCESS, MERGE, "refs/pull/37/merge")
            for key, name in (
                ("checks", "Commander checks"),
                ("image-smoke", "Commander image smoke"),
            )
        ),
    )
    snapshot = Snapshot(
        Invocation(binding, binding, True, State.SUCCESS, 0),
        LocalHandoff(
            binding, HEAD, True, True, Declaration.COMPLETE, Declaration.COMPLETE
        ),
        Publication(binding, 37, HEAD, True),
        PullRequest(REPO, 37, binding.branch, HEAD, "main", BASE, True),
        True,
        (run,),
    )
    return request, snapshot


class Evidence:
    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.calls = 0
        self.hook = lambda: None

    def read(self, request, *, timeout):
        assert 0 < timeout <= 15
        self.calls += 1
        self.hook()
        return self.snapshot


class Provider:
    """In-memory HTTP peer: no keys, network or real provider inputs."""

    def __init__(self, request):
        self.request = request
        self.draft = True
        self.status = "In Progress"
        self.github_comments = []
        self.notion_comments = []
        self.writes = []
        self.calls = []
        self.fail_before = None
        self.fail_after = None
        self.before_write = lambda effect: None
        self.after_write = lambda effect: None
        self.pr_patch = {}
        self.page_patch = {}
        self.gate = "Approved"
        self.blocks = CONTRACT
        self.reply_patch = lambda effect, raw: raw
        self.comment_page = None
        self.notion_page = None

    def page(self):
        return {
            "id": PAGE,
            "archived": False,
            "in_trash": False,
            "properties": {
                "Task ID": {"rich_text": [{"plain_text": self.request.binding.task}]},
                "Owner Gate": {"select": {"name": self.gate}},
                "Status": {
                    "id": "status-id",
                    "type": "status",
                    "status": {"name": self.status},
                },
            },
            **self.page_patch,
        }

    def pr(self):
        return {
            "number": 37,
            "node_id": "PR_synthetic",
            "draft": self.draft,
            "state": "open",
            "merged": False,
            "head": {"sha": HEAD, "ref": "codex/perf-05d", "repo": {"full_name": REPO}},
            "base": {"ref": "main", "repo": {"full_name": REPO}},
            **self.pr_patch,
        }

    def github_row(self, body, identity=1):
        return {
            "id": identity,
            "body": body,
            "user": {"id": 105, "type": "Bot"},
            "issue_url": f"{GITHUB}/repos/{REPO}/issues/37",
            "html_url": f"https://github.com/{REPO}/pull/37#issuecomment-{identity}",
        }

    def notion_row(self, body, identity=BLOCK):
        return {
            "id": identity,
            "created_by": {"id": BOT},
            "parent": {"page_id": PAGE},
            "rich_text": [
                {"type": "text", "plain_text": body, "text": {"content": body}}
            ],
        }

    def __call__(self, url, *, headers, data, timeout, max_bytes, method=None):
        assert 0 < timeout <= 15 and max_bytes <= 1024 * 1024
        assert headers["Authorization"] == "Bearer synthetic-offline"
        method = method or ("GET" if data is None else "POST")
        self.calls.append((method, url))
        path = urlsplit(url).path
        payload = None if data is None else json.loads(data)
        if method == "GET":
            if path.endswith("/pulls/37"):
                raw = self.pr()
            elif path.endswith("/issues/37/comments"):
                page = int(parse_qs(urlsplit(url).query)["page"][0])
                raw = (
                    self.comment_page(page)
                    if self.comment_page
                    else self.github_comments
                )
            elif path == f"/v1/pages/{PAGE}":
                raw = self.page()
            elif path == f"/v1/blocks/{PAGE}/children":
                raw = {"results": self.blocks, "has_more": False, "next_cursor": None}
            elif path == "/v1/comments":
                raw = (
                    self.notion_page(url)
                    if self.notion_page
                    else {
                        "results": self.notion_comments,
                        "has_more": False,
                        "next_cursor": None,
                    }
                )
            else:
                pytest.fail("Unexpected synthetic route " + path)
            return HttpReply(200, json.dumps(raw).encode())
        if path == "/graphql":
            effect = "ready"
            assert payload == {
                "query": "mutation($id:ID!){markPullRequestReadyForReview(input:{pullRequestId:$id}){pullRequest{id isDraft}}}",
                "variables": {"id": "PR_synthetic"},
            }
        elif path.endswith("/issues/37/comments"):
            effect = "github_comment"
            assert set(payload) == {"body"}
        elif method == "PATCH":
            effect = "status"
            assert path == f"/v1/pages/{PAGE}"
            assert set(payload) == {"properties"} and set(payload["properties"]) == {
                "status-id"
            }
        else:
            assert path == "/v1/comments"
            assert set(payload) == {"parent", "rich_text"} and payload["parent"] == {
                "page_id": PAGE
            }
            effect = "notion_comment"
        self.writes.append(effect)
        self.before_write(effect)
        if self.fail_before == effect:
            self.fail_before = None
            raise TimeoutError("synthetic-private-error")
        if effect == "ready":
            self.draft = False
            raw = {
                "data": {
                    "markPullRequestReadyForReview": {
                        "pullRequest": {"id": "PR_synthetic", "isDraft": False}
                    }
                }
            }
        elif effect == "github_comment":
            raw = self.github_row(payload["body"])
            self.github_comments.append(raw)
        elif effect == "status":
            self.status = payload["properties"]["status-id"]["status"]["name"]
            raw = self.page()
        else:
            raw = self.notion_row(payload["rich_text"][0]["text"]["content"])
            self.notion_comments.append(raw)
        self.after_write(effect)
        if self.fail_after == effect:
            self.fail_after = None
            raise TimeoutError("synthetic-private-error")
        return HttpReply(
            201 if effect == "github_comment" else 200,
            json.dumps(self.reply_patch(effect, raw)).encode(),
        )


class Rig:
    def __init__(self, tmp_path):
        self.request, snapshot = candidate()
        self.evidence = Evidence(snapshot)
        self.provider = Provider(self.request)
        github_id = GitHubIdentity(
            REPO, "synthetic-offline", 200, lambda: 100, 105, PermissionProfile.EFFECT
        )
        notion_id = NotionIdentity(BOT, "synthetic-offline", PAGE)
        github = GitHubEffects(
            GitHubEffectClient(github_id, exchange=self.provider), clock=lambda: 0
        )
        notion = NotionEffects(
            NotionEffectClient(notion_id, page=PAGE, exchange=self.provider),
            NotionReadClient(
                notion_id, page=PAGE, exchange=self.provider, clock=lambda: 0
            ),
            revision_heading=HEADING,
            approved_digest=REVISION,
            status_property="status-id",
            clock=lambda: 0,
        )
        self.root = tmp_path / "registry"
        self.root.mkdir(mode=0o700)
        self.task = self.root / self.request.binding.task
        self.task.mkdir(mode=0o700)
        self.run = self.task / self.request.binding.invocation
        self.run.mkdir(mode=0o700)
        self.scope = FileEffectScope(self.root)
        self.usecase = CompleteHandoff(self.evidence, github, notion, self.scope)
        self.journal = self.run / "ci-handoff.json"

    def execute(self):
        return self.usecase.execute(self.request, revision=REVISION)

    def fail_ci(self):
        snapshot = self.evidence.snapshot
        run = snapshot.runs[0]
        self.evidence.snapshot = replace(
            snapshot,
            runs=(
                replace(
                    run,
                    state=State.FAILURE,
                    jobs=(replace(run.jobs[0], state=State.FAILURE), run.jobs[1]),
                ),
            ),
        )


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def test_pass_order_typed_result_and_completed_restart(rig):
    result = rig.execute()
    assert result.decision.outcome is Outcome.PASS
    assert result.event is HandoffEvent.READY_FOR_TL_REVIEW
    assert rig.provider.writes == [
        "ready",
        "github_comment",
        "status",
        "notion_comment",
    ]
    assert not rig.provider.draft and rig.provider.status == "Review"
    assert rig.execute() == result
    assert len(rig.provider.writes) == 4
    record = json.loads(rig.journal.read_text())
    assert all(item["phase"] == "done" for item in record["progress"])
    assert rig.journal.stat().st_mode & 0o777 == 0o600
    assert "synthetic-offline" not in rig.journal.read_text()
    assert "rich_text" not in rig.journal.read_text()
    body = rig.provider.github_comments[0]["body"]
    for expected in (
        "CI PASS",
        "PERF-05D",
        REPO,
        HEAD,
        BASE,
        MERGE,
        "100/attempts/1",
        "Commander checks",
        "Commander image smoke",
    ):
        assert expected in body


@pytest.mark.parametrize("draft", [True, False])
def test_fail_keeps_draft_or_ready_and_routes_blocked(rig, draft):
    rig.fail_ci()
    rig.provider.draft = draft
    result = rig.execute()
    assert (
        result.decision.outcome is Outcome.FAIL
        and result.event is HandoffEvent.CI_FAILED
    )
    assert rig.provider.draft is draft and rig.provider.status == "Blocked"
    assert rig.provider.writes == ["github_comment", "status", "notion_comment"]
    assert "CI FAIL" in rig.provider.github_comments[0]["body"]


def test_already_ready_skips_mutation(rig):
    rig.provider.draft = False
    assert rig.execute().event is HandoffEvent.READY_FOR_TL_REVIEW
    assert "ready" not in rig.provider.writes


@pytest.mark.parametrize("state", [State.PENDING, State.CANCELLED, State.AMBIGUOUS])
def test_nonterminal_no_mutation_or_journal(rig, state):
    snap = rig.evidence.snapshot
    rig.evidence.snapshot = replace(snap, runs=(replace(snap.runs[0], state=state),))
    assert rig.execute().event is None
    assert not rig.provider.writes and not rig.journal.exists()


@pytest.mark.parametrize(
    "effect", ["ready", "github_comment", "status", "notion_comment"]
)
def test_ambiguous_applied_effect_reconciles_without_duplicate(rig, effect):
    rig.provider.fail_after = effect
    assert rig.execute().event is None
    result = rig.execute()
    assert result.event is HandoffEvent.READY_FOR_TL_REVIEW
    assert rig.provider.writes == [
        "ready",
        "github_comment",
        "status",
        "notion_comment",
    ]


@pytest.mark.parametrize(
    "effect", ["ready", "github_comment", "status", "notion_comment"]
)
def test_unapplied_intent_never_retries_mutation(rig, effect):
    rig.provider.fail_before = effect
    assert rig.execute().event is None
    before = list(rig.provider.writes)
    for _ in range(2):
        assert rig.execute().event is None
        assert rig.provider.writes == before
    assert json.loads(rig.journal.read_text())["progress"][-1]["phase"] == "intent"


@pytest.mark.parametrize(
    "part,patch",
    [
        ("pr", {"head": "d" * 40}),
        ("pr", {"base": "d" * 40}),
        ("invocation", {"authorization_current": False}),
        ("local", {"complete": False}),
        ("publication", {"confirmed": False}),
    ],
)
def test_stale_evidence_between_effects_stops_following_writes(rig, part, patch):
    def stale(effect):
        if effect == "github_comment":
            snap = rig.evidence.snapshot
            rig.evidence.snapshot = replace(
                snap, **{part: replace(getattr(snap, part), **patch)}
            )

    rig.provider.after_write = stale
    assert rig.execute().event is None
    assert rig.provider.writes == ["ready", "github_comment"]
    assert rig.provider.status == "In Progress"


def test_new_ci_attempt_after_partial_write_conflicts_with_journal(rig):
    rig.provider.fail_after = "ready"
    assert rig.execute().event is None
    snap = rig.evidence.snapshot
    run = snap.runs[0]
    new = replace(run, attempt=2, jobs=tuple(replace(j, attempt=2) for j in run.jobs))
    rig.evidence.snapshot = replace(snap, runs=(run, new))
    before = rig.journal.read_bytes()
    assert rig.execute().event is None
    assert rig.journal.read_bytes() == before and rig.provider.writes == ["ready"]


@pytest.mark.parametrize("status", ["Review", "Blocked", "Done"])
def test_status_target_without_matching_own_journal_ineligible(rig, status):
    rig.provider.status = status
    assert rig.execute().event is None
    assert not rig.provider.writes and not rig.journal.exists()


def test_completed_status_reverted_is_not_overwritten(rig):
    assert rig.execute().event
    rig.provider.status = "In Progress"
    assert rig.execute().event is None
    assert len(rig.provider.writes) == 4


@pytest.mark.parametrize(
    "change", ["gate", "contract", "page", "node", "head", "draft"]
)
def test_fresh_authority_and_provider_association(rig, change):
    def mutate(effect):
        if effect != "github_comment":
            return
        if change == "gate":
            rig.provider.gate = "Denied"
        elif change == "contract":
            rig.provider.blocks = []
        elif change == "page":
            rig.provider.page_patch = {"id": BOT}
        elif change == "draft":
            rig.provider.draft = True
        else:
            rig.provider.pr_patch = (
                {"node_id": "PR_wrong"}
                if change == "node"
                else {
                    "head": {
                        "sha": "d" * 40,
                        "ref": "codex/perf-05d",
                        "repo": {"full_name": REPO},
                    },
                }
            )

    rig.provider.after_write = mutate
    assert rig.execute().event is None
    assert rig.provider.writes == ["ready", "github_comment"]


@pytest.mark.parametrize(
    "effect", ["ready", "github_comment", "status", "notion_comment"]
)
def test_invalid_write_response_requires_readback_recovery(rig, effect):
    rig.provider.reply_patch = lambda name, raw: {} if name == effect else raw
    assert rig.execute().event is None
    rig.provider.reply_patch = lambda name, raw: raw
    assert rig.execute().event is HandoffEvent.READY_FOR_TL_REVIEW
    assert rig.provider.writes == [
        "ready",
        "github_comment",
        "status",
        "notion_comment",
    ]


@pytest.mark.parametrize("provider", ["github", "notion"])
@pytest.mark.parametrize("change", ["actor", "target", "body", "duplicate", "missing"])
def test_notice_conflicts_after_completion_never_mutate(rig, provider, change):
    assert rig.execute().event
    rows = (
        rig.provider.github_comments
        if provider == "github"
        else rig.provider.notion_comments
    )
    row = rows[0]
    if change == "actor":
        row["user" if provider == "github" else "created_by"]["id"] = 999
    elif change == "target":
        row["issue_url" if provider == "github" else "parent"] = "wrong"
    elif change == "body":
        if provider == "github":
            row["body"] += "conflict"
        else:
            row["rich_text"][0]["plain_text"] += "conflict"
    elif change == "duplicate":
        duplicate = dict(row, id=2 if provider == "github" else PAGE)
        if provider == "github":
            duplicate["html_url"] = f"https://github.com/{REPO}/pull/37#issuecomment-2"
        rows.append(duplicate)
    else:
        rows.clear()
    assert rig.execute().event is None
    assert len(rig.provider.writes) == 4


def test_interrupted_after_remote_effect_recovers(rig):
    def interrupt(effect):
        if effect == "status":
            raise KeyboardInterrupt

    rig.provider.after_write = interrupt
    assert rig.execute().event is None
    rig.provider.after_write = lambda effect: None
    assert rig.execute().event is HandoffEvent.READY_FOR_TL_REVIEW
    assert len(rig.provider.writes) == 4


def test_concurrent_scope_excludes_effects_and_releases_on_error(rig):
    with rig.scope.acquire(rig.request):
        assert rig.execute().event is None
        assert not rig.provider.writes
    assert rig.execute().event
    with (
        rig.scope.acquire(rig.request),
        pytest.raises(ReconciliationRequired),
        rig.scope.acquire(rig.request),
    ):
        pytest.fail("Concurrent lock acquired")


@pytest.mark.parametrize("path", ["registry.lock", "PERF-05D/lock"])
def test_existing_dispatch_lock_names_exclude_effects(rig, path):
    import fcntl

    with (rig.root / path).open("w") as lock:
        os.chmod(rig.root / path, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert rig.execute().event is None
        assert not rig.provider.writes
    assert rig.execute().event


@pytest.mark.parametrize(
    "bad", ["json", "extra", "plan", "order", "phase", "version", "oversized"]
)
def test_malformed_or_conflicting_journal_never_overwritten(rig, bad):
    rig.provider.fail_after = "ready"
    rig.execute()
    record = json.loads(rig.journal.read_text())
    if bad == "extra":
        record["unexpected"] = True
    elif bad == "plan":
        record["plan"]["github_actor"] = True
    elif bad == "order":
        record["progress"][0]["step"] = "status"
    elif bad == "phase":
        record["progress"][0]["phase"] = "unknown"
    elif bad == "version":
        record["version"] = True
    raw = (
        "{"
        if bad == "json"
        else "x" * (128 * 1024 + 1)
        if bad == "oversized"
        else json.dumps(record)
    )
    rig.journal.write_text(raw)
    assert rig.execute().event is None
    assert rig.journal.read_text() == raw and rig.provider.writes == ["ready"]


@pytest.mark.parametrize(
    "kind",
    [
        "journal-symlink",
        "run-symlink",
        "root-symlink",
        "public",
        "hardlink",
        "fifo",
        "superseded",
    ],
)
def test_unsafe_registry_paths_fail_closed(rig, tmp_path, kind):
    outside = tmp_path / "outside"
    outside.write_text("untouched")
    if kind == "journal-symlink":
        rig.journal.symlink_to(outside)
    elif kind == "run-symlink":
        rig.run.rmdir()
        rig.run.symlink_to(tmp_path, target_is_directory=True)
    elif kind == "root-symlink":
        link = tmp_path / "link"
        link.symlink_to(rig.root, target_is_directory=True)
        rig.usecase.scope = FileEffectScope(link)
    elif kind == "public":
        rig.run.chmod(0o755)
    elif kind == "hardlink":
        os.link(outside, rig.journal)
    elif kind == "fifo":
        os.mkfifo(rig.journal, 0o600)
    else:
        (rig.task / "run-000002").mkdir(mode=0o700)
    assert rig.execute().event is None
    assert not rig.provider.writes and outside.read_text() == "untouched"


def test_preexisting_atomic_temp_is_not_replaced(rig):
    temp = rig.journal.with_suffix(".tmp")
    temp.write_text("interrupted persistence")
    assert rig.execute().event is None
    assert temp.read_text() == "interrupted persistence" and not rig.provider.writes


def test_direct_request_and_revision_validation_no_effects(rig):
    for revision in ("", True, "unapproved"):
        with pytest.raises(InvalidInput):
            rig.usecase.execute(rig.request, revision=revision)
    with pytest.raises(InvalidInput):
        rig.usecase.execute(replace(rig.request, pr=True), revision=REVISION)
    assert not rig.provider.calls and not rig.journal.exists()


def test_complete_bounded_github_pagination_before_any_comment(rig):
    rows = [rig.provider.github_row("unrelated", identity=n) for n in range(1, 101)]
    rig.provider.comment_page = lambda page: rows
    assert rig.execute().event is None
    assert rig.provider.writes == ["ready"]
    # Duplicate IDs on page 2 stop the bounded inventory.
    assert (
        len([url for method, url in rig.provider.calls if "/issues/37/comments" in url])
        == 2
    )


def test_full_pagination_limits_do_not_accept_partial_comment_match(rig):
    rig.provider.comment_page = lambda page: [
        rig.provider.github_row("unrelated", identity=page * 100 + n)
        for n in range(1, 101)
    ]
    assert rig.execute().event is None
    assert rig.provider.writes == ["ready"]
    assert (
        len([url for method, url in rig.provider.calls if "/issues/37/comments" in url])
        == 10
    )


def test_notion_repeated_cursor_incomplete_inventory_stops(rig):
    rig.provider.notion_page = lambda url: {
        "results": [rig.provider.notion_row("unrelated")],
        "has_more": True,
        "next_cursor": BLOCK,
    }
    assert rig.execute().event is None
    assert rig.provider.writes == ["ready", "github_comment", "status"]
    assert rig.provider.status == "Review"


def test_notice_read_timeout_sanitized_and_no_write_replay(rig):
    original = rig.provider.comment_page

    def timeout(page):
        raise TimeoutError("synthetic-private-error")

    rig.provider.comment_page = timeout
    result = rig.execute()
    assert result.event is None and "synthetic-private-error" not in repr(result)
    assert rig.provider.writes == ["ready"]
    rig.provider.comment_page = original
    assert rig.execute().event is HandoffEvent.READY_FOR_TL_REVIEW


def test_locks_released_between_effects_and_final_recheck(rig):
    from contextlib import contextmanager

    acquired, released = [], []
    original = rig.usecase.scope

    class ObservedScope:
        @contextmanager
        def acquire(self, request):
            assert len(acquired) == len(released)
            with original.acquire(request) as journal:
                acquired.append(len(rig.provider.writes))
                yield journal
            released.append(len(rig.provider.writes))

    rig.usecase.scope = ObservedScope()
    assert rig.execute().event
    assert acquired == [0, 1, 2, 3, 4] and released == [1, 2, 3, 4, 4]


def test_changed_journal_during_remote_write_never_silently_overwritten(rig):
    changed = b'{"unexpected":"concurrent writer"}'

    def change(effect):
        if effect == "ready":
            rig.journal.write_bytes(changed)

    rig.provider.after_write = change
    assert rig.execute().event is None
    assert rig.journal.read_bytes() == changed and rig.provider.writes == ["ready"]


def test_oversized_plan_rejected_before_first_mutation(rig):
    snap = rig.evidence.snapshot
    run = snap.runs[0]
    extra = Job(100, 1, "unrelated", "x" * (128 * 1024), State.SUCCESS, MERGE, None)
    rig.evidence.snapshot = replace(
        snap, runs=(replace(run, jobs=run.jobs + (extra,)),)
    )
    assert rig.execute().event is None
    assert not rig.provider.writes and not rig.journal.exists()


@pytest.mark.parametrize(
    "effect", ["ready", "github_comment", "status", "notion_comment"]
)
def test_denied_mutation_stops_and_intent_never_replayed(rig, effect):
    real = rig.provider
    paths = {
        "ready": "/graphql",
        "github_comment": "/issues/37/comments",
        "status": "/v1/pages/" + PAGE,
        "notion_comment": "/v1/comments",
    }

    def denied(url, **kwargs):
        if kwargs.get("data") is not None and url.endswith(paths[effect]):
            real.writes.append(effect)
            return HttpReply(403, b"synthetic-private-denial")
        return real(url, **kwargs)

    rig.usecase.github.client.exchange = denied
    rig.usecase.notion.client.exchange = denied
    assert rig.execute().event is None
    before = real.writes[:]
    assert rig.execute().event is None and real.writes == before


def test_ci_pending_latest_attempt_does_not_touch_completed_journal(rig):
    assert rig.execute().event
    before = rig.journal.read_bytes()
    snap = rig.evidence.snapshot
    run = snap.runs[0]
    pending = replace(
        run,
        attempt=2,
        state=State.PENDING,
        jobs=tuple(replace(job, attempt=2, state=State.PENDING) for job in run.jobs),
    )
    rig.evidence.snapshot = replace(snap, runs=(run, pending))
    result = rig.execute()
    assert result.decision.outcome is Outcome.PENDING and result.event is None
    assert len(rig.provider.writes) == 4 and rig.journal.read_bytes() == before


def test_notion_full_pagination_limit_and_unverified_status_property(rig):
    rig.provider.notion_page = lambda url: {
        "results": [
            rig.provider.notion_row("unrelated", identity=str(len(rig.provider.calls)))
        ],
        "has_more": True,
        "next_cursor": BLOCK,
    }
    assert rig.execute().event is None
    assert rig.provider.writes == ["ready", "github_comment", "status"]
    assert rig.provider.status == "Review"


def test_wrong_status_property_blocks_all_effects(rig):
    page = rig.provider.page()
    page["properties"]["Status"]["id"] = "unapproved-id"
    rig.provider.page_patch = page
    assert rig.execute().event is None and not rig.provider.writes


@pytest.mark.parametrize("verdict", [Outcome.PASS, Outcome.FAIL])
def test_status_failure_leaves_only_ci_evidence_without_handoff_event(rig, verdict):
    if verdict is Outcome.FAIL:
        rig.fail_ci()
    rig.provider.fail_before = "status"
    result = rig.execute()
    assert result.decision.outcome is verdict and result.event is None
    assert rig.provider.status == "In Progress" and not rig.provider.notion_comments
    body = rig.provider.github_comments[0]["body"]
    assert body.startswith(f"CI {verdict}\n")
    assert all(event.value not in body for event in HandoffEvent)
    for evidence in (
        "PERF-05D",
        REPO,
        HEAD,
        BASE,
        MERGE,
        "100/attempts/1",
        "Commander checks",
        "Commander image smoke",
    ):
        assert evidence in body
    # The unapplied Status intent still stops recovery without duplicate writes.
    writes = rig.provider.writes[:]
    journal = rig.journal.read_bytes()
    assert rig.execute().event is None
    assert rig.provider.writes == writes and rig.journal.read_bytes() == journal
    assert len(rig.provider.github_comments) == 1


@pytest.mark.parametrize(
    "verdict,status,event",
    [
        (Outcome.PASS, "Review", HandoffEvent.READY_FOR_TL_REVIEW),
        (Outcome.FAIL, "Blocked", HandoffEvent.CI_FAILED),
    ],
)
def test_completed_handoff_event_reserved_for_final_routing_notice(
    rig, verdict, status, event
):
    if verdict is Outcome.FAIL:
        rig.fail_ci()

    def check_preceding_effects(effect):
        if effect == "notion_comment":
            assert rig.provider.status == status
            assert not rig.provider.notion_comments
            assert len(rig.provider.github_comments) == 1
            record = json.loads(rig.journal.read_text())
            preceding = {item["step"]: item["phase"] for item in record["progress"]}
            assert preceding["status"] == "done"
            assert preceding["github_comment"] == "done"
            if verdict is Outcome.PASS:
                assert not rig.provider.draft and preceding["ready"] == "done"

    rig.provider.before_write = check_preceding_effects
    result = rig.execute()
    assert result.decision.outcome is verdict and result.event is event
    github = rig.provider.github_comments[0]["body"]
    notion = rig.provider.notion_comments[0]["rich_text"][0]["plain_text"]
    assert github.startswith(f"CI {verdict}\n")
    assert all(value.value not in github for value in HandoffEvent)
    assert notion.startswith(f"{event} PERF-05D ")
    marker = notion.splitlines()[-1]
    assert github.endswith(f"<!-- {marker} -->")
    assert rig.provider.writes == (
        (["ready"] if verdict is Outcome.PASS else [])
        + ["github_comment", "status", "notion_comment"]
    )
    # Same marker/content and completed journal are adopted without mutation.
    writes = rig.provider.writes[:]
    assert rig.execute() == result and rig.provider.writes == writes
