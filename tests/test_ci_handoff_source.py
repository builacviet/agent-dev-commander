"""Offline candidate/receipt contract and real dependency wiring regressions."""

import copy
import json
from dataclasses import asdict, replace
from unittest.mock import Mock

import pytest
from commander.application.ci_handoff.evidence import (
    Declaration,
    EvidenceUnavailable,
    Outcome,
    State,
)
from commander.application.ci_handoff.policy import decide
from commander.composition.ci_handoff_deps import (
    AuthorizedHandoffInputs,
    authorized_post_exit_dependencies,
)
from commander.infrastructure.ci_handoff import ReadBudget
from commander.infrastructure.ci_handoff.handoff_source import (
    RECEIPT,
    REQUIRED_CHECKS,
    InvocationOptIn,
)
from commander.infrastructure.ci_handoff.transport import GitHubReadClient
from test_ci_handoff_integration import integrated as integrated  # noqa: PLC0414
from test_ci_handoff_integration import observe
from test_ci_handoff_reader import marker_setup as marker_setup  # noqa: PLC0414
from test_ci_handoff_reader import setup as setup  # noqa: PLC0414


def compose(r):
    return authorized_post_exit_dependencies(
        r.concrete_inputs, monotonic=r.s.clock.now, sleep=r.s.clock.sleep
    )


def configure(r):
    s = r.s
    r.actor = {"id": 352479980, "login": "builacviet-wfc-coder[bot]", "type": "Bot"}
    s.pr["user"] = r.actor.copy()
    s.pr["id"] = 34
    r.discovery = f"/repos/{s.binding.repository}/pulls?state=open&head=builacviet:{s.binding.branch}&base=main&per_page=100&page=1"
    # GitHub list and detail responses are distinct shapes, never shared dicts.
    r.list_pr = copy.deepcopy(s.pr)
    r.list_pr.pop("merged")
    r.list_pr["head"]["repo"]["description"] = "List-only repository metadata"
    r.list_pr["user"]["avatar_url"] = "https://example.invalid/list-avatar"
    r.list_pr["body"] = "List snapshot description"
    s.pr["body"] = "Detail description"
    s.pr["head"]["repo"]["description"] = "Detail repository metadata"
    s.pr["user"]["avatar_url"] = "https://example.invalid/detail-avatar"
    s.github.routes[r.discovery] = [r.list_pr]
    r.receipt = {
        **asdict(s.binding),
        "approved_base": s.request.base,
        "page": r.pins.page,
        "revision": r.pins.revision,
        "pr": s.request.pr,
        "head": s.request.head,
        "version": 1,
        "checks": dict.fromkeys(REQUIRED_CHECKS, "declared_pass"),
        "self_review": "declared_complete",
        "ac_mapping": "declared_complete",
        "limitations": ["Docker unavailable; hosted image smoke pending"],
    }
    r.comment = {
        "id": 50,
        "body": "",
        "user": r.actor.copy(),
        "issue_url": f"https://api.github.com/repos/{s.binding.repository}/issues/34",
    }
    r.comments["github"].append(r.comment)
    update_receipt(r)
    r.concrete_inputs = AuthorizedHandoffInputs(
        r.inputs.root,
        r.pins,
        InvocationOptIn(
            r.assignment, s.binding, s.request.head, 352479980, r.actor["login"]
        ),
        r.inputs.github,
        r.inputs.notion,
        r.inputs.exchange,
    )
    r.operation = compose(r)
    return r


def update_receipt(r):
    r.comment["body"] = f"Coder declaration\n```{RECEIPT}\n{json.dumps(r.receipt)}\n```"


@pytest.fixture
def concrete(integrated, marker_setup):
    return configure(integrated)


@pytest.mark.parametrize("failed", [False, True])
def test_concrete_source_ci_and_restart(concrete, failed):
    r = concrete
    if failed:
        r.s.run["conclusion"] = r.s.jobs[0]["conclusion"] = "failure"
    result = observe(r)
    assert result.observation.decision.outcome is (
        Outcome.FAIL if failed else Outcome.PASS
    )
    assert len(r.writes) == (3 if failed else 4)
    source = r.operation.candidates
    assert source is r.operation.poll.reader.verified
    inv, local, _ = source.read(r.s.request, budget=ReadBudget(15, r.s.clock.now))
    assert inv.terminal is State.SUCCESS
    assert local.checks is local.self_review is Declaration.COMPLETE
    before = list(r.writes)
    r.operation = compose(r)
    assert observe(r).observation.handoff.event is not None
    assert r.writes == before


@pytest.mark.parametrize(
    "field",
    [
        "task",
        "repository",
        "branch",
        "approved_base",
        "page",
        "revision",
        "session",
        "invocation",
        "pr",
        "head",
        "version",
    ],
)
def test_receipt_exact_binding(concrete, field):
    r = concrete
    r.receipt[field] = 2 if field in ("pr", "version") else "wrong"
    update_receipt(r)
    assert observe(r).observation is None
    assert not r.writes


@pytest.mark.parametrize(
    "damage",
    [
        "missing",
        "prose",
        "duplicate",
        "actor",
        "login",
        "type",
        "association",
        "checks",
        "check_failure",
        "review",
        "ac",
        "extra",
        "limits",
        "bool_version",
        "json_duplicate",
        "bad_fence",
        "oversized",
        "duplicate_comment_id",
    ],
)
def test_receipt_fail_closed(concrete, damage):
    r = concrete
    if damage == "missing":
        r.comments["github"].clear()
    elif damage == "prose":
        r.comment["body"] = "READY_FOR_TL_REVIEW checks PASS <!-- coder-handoff:v1 -->"
    elif damage == "duplicate":
        r.comments["github"].append({**r.comment, "id": 51})
    elif damage == "duplicate_comment_id":
        r.comments["github"].append(r.comment.copy())
    elif damage in ("actor", "login", "type"):
        r.comment["user"][{"actor": "id", "login": "login", "type": "type"}[damage]] = (
            "wrong"
        )
    elif damage == "association":
        r.comment["issue_url"] += "0"
    elif damage == "json_duplicate":
        r.comment["body"] = r.comment["body"].replace(
            '"version": 1', '"version": 1, "version": 1'
        )
    elif damage == "bad_fence":
        r.comment["body"] += RECEIPT
    elif damage == "oversized":
        r.comment["body"] = "x" * 65537
    else:
        if damage == "checks":
            r.receipt["checks"].pop("pytest")
        elif damage == "check_failure":
            r.receipt["checks"]["pytest"] = "declared_fail"
        elif damage in ("review", "ac"):
            r.receipt["self_review" if damage == "review" else "ac_mapping"] = (
                "independent_pass"
            )
        elif damage == "extra":
            r.receipt["acceptance"] = "PASS"
        elif damage == "limits":
            r.receipt["limitations"] = ["x" * 513]
        else:
            r.receipt["version"] = True
        update_receipt(r)
    assert observe(r).observation is None
    assert not r.writes


@pytest.mark.parametrize(
    "damage",
    [
        "missing",
        "multiple",
        "closed",
        "fork",
        "target",
        "head",
        "base",
        "actor",
        "discovery",
    ],
)
def test_exact_publication(concrete, damage):
    r = concrete
    if damage == "missing":
        r.s.github.routes[r.discovery] = []
    elif damage == "multiple":
        r.s.github.routes[r.discovery] = [r.s.pr, {**r.s.pr, "id": 35, "number": 35}]
    elif damage == "discovery":
        raw = copy.deepcopy(r.s.pr)
        raw["user"]["id"] = 1
        r.s.github.routes[r.discovery] = [raw]
    elif damage == "closed":
        r.s.pr["state"] = "closed"
    elif damage == "fork":
        r.s.pr["head"]["repo"]["full_name"] = "other/repo"
    elif damage == "target":
        r.s.pr["base"]["ref"] = "other"
    elif damage in ("head", "base"):
        if damage == "head":
            r.s.pr["head"]["sha"] = "f" * 40
        else:
            r.s.github.routes[f"/repos/{r.s.binding.repository}/git/ref/heads/main"][
                "object"
            ]["sha"] = "f" * 40
    else:
        r.s.pr["user"]["id"] = 1
    assert observe(r).observation is None
    assert not r.writes


@pytest.mark.parametrize(
    "path",
    [
        ("number",),
        ("state",),
        ("user", "id"),
        ("user", "login"),
        ("user", "type"),
        ("head", "ref"),
        ("head", "sha"),
        ("head", "repo", "full_name"),
        ("base", "ref"),
        ("base", "sha"),
        ("base", "repo", "full_name"),
    ],
)
def test_discovery_semantic_conflicts_refuse_effects(concrete, path):
    r = concrete
    value = r.list_pr
    for key in path[:-1]:
        value = value[key]
    value[path[-1]] = 99 if path[-1] in ("number", "id") else "wrong"
    with pytest.raises(EvidenceUnavailable):
        r.operation.candidates.read(r.s.request, budget=ReadBudget(15, r.s.clock.now))
    assert not r.writes


@pytest.mark.parametrize("merged", [None, True, 0])
def test_exact_detail_requires_unmerged_boolean(concrete, merged):
    r = concrete
    if merged is None:
        r.s.pr.pop("merged")
    else:
        r.s.pr["merged"] = merged
    assert observe(r).observation is None
    assert not r.writes


@pytest.mark.parametrize(
    "damage",
    [
        "authority",
        "prompt",
        "worktree",
        "superseded",
        "dirty",
        "nonzero",
        "terminal",
        "result",
        "session",
    ],
)
def test_local_binding_before_any_provider_read(concrete, damage):
    r = concrete
    if damage in ("authority", "prompt", "worktree", "session"):
        path = r.s.run_dir / "invocation.json"
        value = json.loads(path.read_text())
        value[
            {
                "authority": "operation",
                "prompt": "prompt_sha256",
                "worktree": "worktree",
                "session": "session",
            }[damage]
        ] = "wrong"
        path.write_text(json.dumps(value))
    elif damage == "superseded":
        r.s.run_dir.with_name("run-000002").mkdir()
    elif damage == "terminal":
        (r.s.run_dir / "events.jsonl").write_text(
            '{"type":"thread.started","thread_id":"wrong"}\n{"type":"turn.failed"}\n'
        )
    elif damage == "result":
        r.result = replace(r.result, log_directory="relative")
    else:
        path = r.s.run_dir / "outcome.json"
        value = json.loads(path.read_text())
        if damage == "dirty":
            value["worktree_after"]["dirty"] = True
        else:
            value["exit_code"] = 1
        path.write_text(json.dumps(value))
    assert observe(r).observation is None
    assert not r.s.github.calls and not r.s.notion.calls and not r.writes


def test_absent_opt_in_no_provider_initialization(concrete):
    inputs = replace(
        concrete.concrete_inputs, opt_in=None, exchange=Mock(side_effect=AssertionError)
    )
    assert authorized_post_exit_dependencies(inputs) is None
    assert authorized_post_exit_dependencies() is None
    assert not concrete.s.github.calls and not concrete.s.notion.calls


@pytest.mark.parametrize(
    "change", ["github", "notion", "revision", "coder", "assignment"]
)
def test_missing_wrong_pins_before_reads(concrete, change):
    r = concrete
    inputs = r.concrete_inputs
    if change == "github":
        inputs = replace(inputs, github=replace(inputs.github, bot_id=1))
    elif change == "notion":
        inputs = replace(inputs, notion=replace(inputs.notion, bot_id="wrong"))
    elif change == "revision":
        inputs = replace(inputs, pins=replace(inputs.pins, revision="unpinned"))
    elif change == "coder":
        inputs = replace(inputs, opt_in=replace(inputs.opt_in, coder_actor=1))
    else:
        inputs = replace(
            inputs,
            opt_in=replace(
                inputs.opt_in, binding=replace(inputs.opt_in.binding, task="OTHER")
            ),
        )
    with pytest.raises(EvidenceUnavailable):
        authorized_post_exit_dependencies(inputs)
    assert not r.s.github.calls and not r.s.notion.calls and not r.writes


def test_receipt_edit_after_poll_blocks_effects(concrete):
    r = concrete
    poll = r.operation.poll.execute

    def changed(request):
        decision = poll(request)
        r.receipt["limitations"] = ["Changed declaration"]
        update_receipt(r)
        return decision

    r.operation.poll.execute = changed
    result = observe(r)
    assert result.observation.handoff.event is None
    assert not r.writes


def test_shared_budget_not_reset_for_receipt(concrete):
    r = concrete
    source = r.operation.candidates
    assert source.verify(r.assignment, r.result)
    budget = ReadBudget(15, r.s.clock.now)
    budget.requests = 80
    with pytest.raises(EvidenceUnavailable, match="request limit"):
        source.read(r.s.request, budget=budget)
    budget = ReadBudget(15, r.s.clock.now)
    budget.bytes = 8 * 1024 * 1024
    with pytest.raises(EvidenceUnavailable, match="byte limit"):
        source.read(r.s.request, budget=budget)


def test_incomplete_pagination_refused(concrete):
    r = concrete
    # Ten full pages cannot prove inventory completion.
    client = r.operation.candidates.github.client
    original = client.read

    def read(resource, **kwargs):
        if "/comments?" in resource:
            page = int(resource.split("page=")[-1])
            from commander.infrastructure.ci_handoff import ReadResponse

            return ReadResponse(
                200,
                json.dumps(
                    [{**r.comment, "id": page * 100 + i} for i in range(100)]
                ).encode(),
            )
        return original(resource, **kwargs)

    client.read = read
    assert observe(r).observation is None
    assert not r.writes


@pytest.mark.parametrize(
    "query",
    [
        "state=closed&head=builacviet:codex/task&base=main",
        "state=open&head=other:codex/task&base=main",
        "state=open&head=builacviet:codex/task&base=other",
        "state=open&base=main",
        "state=open&head=builacviet:codex/task&base=main&extra=yes",
    ],
)
def test_transport_discovery_restriction(concrete, query):
    client = GitHubReadClient(
        concrete.inputs.github, exchange=Mock(side_effect=AssertionError)
    )
    with pytest.raises(EvidenceUnavailable):
        client.read(
            f"/repos/{concrete.s.binding.repository}/pulls?{query}&per_page=100&page=1",
            timeout=15,
            max_bytes=1024,
        )


@pytest.mark.parametrize("change", ["revision", "gate", "status"])
def test_current_notion_authority_refusal(concrete, change):
    r = concrete
    if change == "revision":
        r.concrete_inputs = replace(
            r.concrete_inputs, pins=replace(r.pins, revision="f" * 64)
        )
        r.operation = compose(r)
    elif change == "gate":
        r.s.properties["Owner Gate"]["select"]["name"] = "Rejected"
    else:
        r.s.properties["Status"]["status"]["name"] = "Done"
    assert observe(r).observation is None
    assert not r.writes


@pytest.mark.parametrize("change", ["registry", "pr", "notion"])
def test_rechecks_after_receipt_read(concrete, change):
    r = concrete
    source = r.operation.candidates
    receipt = source._receipt

    def mutate(request, budget):
        result = receipt(request, budget)
        if change == "registry":
            r.s.run_dir.with_name("run-000002").mkdir()
        elif change == "pr":
            r.s.pr["head"]["sha"] = "f" * 40
        else:
            r.s.properties["Owner Gate"]["select"]["name"] = "Rejected"
        return result

    source._receipt = mutate
    assert observe(r).observation is None
    assert not r.writes


def test_concrete_pending_to_terminal(concrete):
    r = concrete
    r.s.run.update(status="in_progress", conclusion=None)

    def sleep(seconds):
        assert seconds <= 30
        r.s.clock.sleep(seconds)
        r.s.run.update(status="completed", conclusion="success")

    r.operation.poll.sleep = sleep
    assert observe(r).observation.decision.outcome is Outcome.PASS
    assert len(r.writes) == 4


@pytest.mark.parametrize("applied", [False, True])
def test_concrete_partial_effect_recovery(concrete, applied):
    r = concrete
    exchange = r.inputs.exchange
    fired = False

    def fail(url, **kwargs):
        nonlocal fired
        if (
            kwargs.get("data") is not None
            and url.endswith("/issues/34/comments")
            and not fired
        ):
            fired = True
            if applied:
                exchange(url, **kwargs)
            raise ConnectionError("synthetic interruption")
        return exchange(url, **kwargs)

    r.concrete_inputs = replace(r.concrete_inputs, exchange=fail)
    r.operation = compose(r)
    assert observe(r).observation.handoff.event is None
    before = list(r.writes)
    r.operation = compose(r)
    recovered = observe(r)
    if applied:
        assert recovered.observation.handoff.event is not None
        assert (
            r.writes.count(f"/repos/{r.s.binding.repository}/issues/34/comments") == 1
        )
    else:
        assert recovered.observation.handoff.event is None
        assert r.writes == before


def test_independent_success_enum_cannot_stand_in_for_declaration(concrete):
    r = concrete
    reader = r.operation.poll.reader
    snapshot = reader.read(r.s.request, timeout=15)
    assert (
        decide(
            r.s.request,
            replace(snapshot, local=replace(snapshot.local, checks=State.SUCCESS)),
        ).outcome
        is Outcome.RECONCILE
    )


@pytest.mark.parametrize("changed", [False, True])
def test_correction_round_retains_earlier_receipts(concrete, changed):
    r = concrete
    previous = copy.deepcopy(r.comment)
    previous["id"] = 49
    if changed:
        older = {**r.receipt, "head": "e" * 40, "revision": "f" * 64}
        previous["body"] = f"```{RECEIPT}\n{json.dumps(older)}\n```"
    r.comments["github"].insert(0, previous)
    # An authorized correction stays in the same session, but advances invocation.
    current = replace(r.s.binding, invocation="run-000002")
    r.s.run_dir = r.s.run_dir.rename(r.s.run_dir.with_name(current.invocation))
    path = r.s.run_dir / "invocation.json"
    metadata = json.loads(path.read_text())
    metadata.update(
        operation="resume",
        session=current.session,
        prior_invocation="run-000001",
        invocation=current.invocation,
    )
    path.write_text(json.dumps(metadata))
    r.assignment = replace(
        r.assignment,
        binding=replace(r.assignment.binding, operation="resume"),
        session=current.session,
        prior_invocation="run-000001",
    )
    r.result = replace(r.result, log_directory=str(r.s.run_dir))
    r.s.binding = current
    r.s.request = replace(r.s.request, binding=current)
    r.receipt["invocation"] = current.invocation
    update_receipt(r)
    r.concrete_inputs = replace(
        r.concrete_inputs,
        opt_in=replace(
            r.concrete_inputs.opt_in, assignment=r.assignment, binding=current
        ),
    )
    r.operation = compose(r)
    assert observe(r).observation.decision.outcome is Outcome.PASS
    assert len(r.writes) == 4
    before = list(r.writes)
    r.operation = compose(r)
    assert observe(r).observation.handoff.event is not None
    assert r.writes == before


@pytest.mark.parametrize(
    "damage", ["stale_only", "future", "current_conflict", "malformed_history"]
)
def test_historical_receipt_never_substitutes_for_current(concrete, damage):
    r = concrete
    other = copy.deepcopy(r.comment)
    other["id"] = 49
    receipt = copy.deepcopy(r.receipt)
    if damage == "stale_only":
        # No current receipt, even if an older valid declaration exists.
        r.operation.candidates.opt_in = replace(
            r.concrete_inputs.opt_in,
            binding=replace(r.s.binding, invocation="run-000002"),
        )
        r.comments["github"].clear()
    elif damage == "future":
        receipt["invocation"] = "run-000002"
    elif damage == "current_conflict":
        receipt["head"] = "e" * 40
    else:
        receipt["invocation"] = "run-000000"
        receipt["checks"].pop("pytest")
    other["body"] = f"```{RECEIPT}\n{json.dumps(receipt)}\n```"
    r.comments["github"].append(other)
    request = r.s.request
    if damage == "stale_only":
        request = replace(
            request, binding=replace(request.binding, invocation="run-000002")
        )
    with pytest.raises(EvidenceUnavailable):
        r.operation.candidates._receipt(request, ReadBudget(15, r.s.clock.now))
    assert not r.writes


def test_receipt_v1_publisher_comment_format_is_consumed(concrete):
    # Exact compact JSON, fence and marker emitted by github-coder receipt-v1.
    import hashlib

    r = concrete
    receipt = r.receipt
    identity = f"{receipt['repository']}\n{receipt['task']}\n{receipt['pr']}\n{receipt['invocation']}"
    marker = hashlib.sha256(identity.encode("ascii")).hexdigest()
    encoded = json.dumps(
        receipt, ensure_ascii=True, sort_keys=True, separators=(",", ":")
    )
    r.comment["body"] = (
        f"```{RECEIPT}\n{encoded}\n```\n\n<!-- coder-receipt:v1:{marker} -->"
    )
    assert observe(r).observation.decision.outcome is Outcome.PASS
