"""Read-only recorded lifecycle, concurrency, compatibility and UI regressions."""

import hashlib
import json
import os
import shutil
import subprocess
import threading
from dataclasses import asdict
from pathlib import Path

import pytest
from test_commander_monitor import registry as registry  # noqa: PLC0414

from commander.application.ci_handoff.effects import HandoffEvent, HandoffResult
from commander.application.ci_handoff.evidence import (
    Binding,
    Decision,
    HandoffRequest,
    Outcome,
)
from commander.application.ci_handoff.post_exit import (
    HandoffPins,
    Observation,
    ObservationPhase,
)
from commander.application.dispatch.preflight import (
    AssignmentBinding,
    VerifiedAssignment,
)
from commander.application.monitor.queries import DetailRequest, HistoryQuery
from commander.composition.monitor_deps import monitor_queries
from commander.infrastructure.monitor import reader
from commander.interfaces.monitor.http import ASSETS, detail_response, metadata_response

REPO = "builacviet/agent-dev-commander"
HEAD, BASE, MERGE = "a" * 40, "b" * 40, "c" * 40
SESSION = "11111111-1111-1111-1111-111111111111"


def write(run, name, value):
    path = run / name
    path.write_text(json.dumps(value))
    path.chmod(0o600)


@pytest.fixture
def observed(registry):
    root, run = registry
    assignment = VerifiedAssignment(
        AssignmentBinding(
            "TASK-1",
            REPO,
            BASE,
            "codex/task-1",
            "/synthetic/worktree",
            "gpt-6.1-sol",
            "medium",
            "false",
            "auto_review",
            "start",
            "d" * 64,
        )
    )
    meta = json.loads((run / "invocation.json").read_text())
    meta.update(asdict(assignment.binding))
    write(run, "invocation.json", meta)
    write(
        run,
        "outcome.json",
        {
            "exit_code": 0,
            "ended_at": "2026-01-01T00:01:00+00:00",
            "worktree_after": {"head": HEAD, "dirty": False},
        },
    )
    request = HandoffRequest(
        Binding("TASK-1", REPO, "codex/task-1", SESSION, run.name), 42, HEAD, BASE
    )
    pins = HandoffPins(
        SESSION, "e" * 64, "Approved revision", "status-id", 7, "f" * 40, 105, SESSION
    )
    digest = hashlib.sha256(
        json.dumps(asdict(assignment), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()

    def save(phase="polling", outcome="PENDING", event=None):
        decision = Decision(
            Outcome(outcome), "Synthetic recorded reason", 123, 1, MERGE
        )
        handoff = (
            HandoffResult(decision, HandoffEvent(event), "Synthetic recorded handoff")
            if event
            else None
        )
        record = {
            "version": 1,
            "binding": {
                "request": asdict(request),
                "assignment_digest": digest,
                "pins": asdict(pins),
            },
            "observation": asdict(
                Observation(ObservationPhase(phase), decision, handoff)
            ),
            "timestamp": "2026-01-01T00:02:00+00:00",
        }
        write(run, "ci-handoff-observation.json", record)
        return record

    save()
    return root, run, save


def projection(root):
    return metadata_response(monitor_queries(root).history.execute()[0])


@pytest.mark.parametrize(
    "phase,outcome,event,status",
    [
        ("polling", "PENDING", None, "CI pending (recorded)"),
        ("effects", "PASS", None, "CI PASS (recorded)"),
        ("effects", "FAIL", None, "CI FAIL (recorded)"),
        ("complete", "PASS", "READY_FOR_TL_REVIEW", "Ready for TL review (recorded)"),
        ("complete", "FAIL", "CI_FAILED", "Blocked by CI failure (recorded)"),
        (
            "incomplete",
            "TIMEOUT",
            None,
            "CI wait timed out (recorded) / handoff incomplete",
        ),
        (
            "incomplete",
            "INTERRUPTED",
            None,
            "Interrupted (recorded) / handoff incomplete",
        ),
        ("incomplete", "RECONCILE", None, "Reconcile (recorded) / handoff incomplete"),
        (
            "incomplete",
            "UNAVAILABLE",
            None,
            "Evidence unavailable (recorded) / handoff incomplete",
        ),
        ("incomplete", "PASS", None, "CI PASS (recorded) / handoff incomplete"),
    ],
)
def test_recorded_lifecycle_mapping_and_no_invented_fields(
    observed, phase, outcome, event, status
):
    root, run, save = observed
    save(phase, outcome, event)
    row = projection(root)
    assert row["latest"] is True
    assert row["invocation_state"] == "Stopped - reconcile"
    progress = row["lifecycle"]
    assert progress["status"] == status
    assert progress["phase"] == phase
    assert progress["ci_outcome"] == outcome
    assert progress["handoff"] == event
    assert progress["head"] == HEAD
    assert progress["pr_url"] == f"https://github.com/{REPO}/pull/42"
    assert progress["observed_at"] == "2026-01-01T00:02:00+00:00"
    assert (
        progress["local_checks"]
        == progress["tl_review"]
        == progress["owner_merge"]
        == "Unknown"
    )
    assert (
        progress["required_jobs"]
        is progress["ci_wait_seconds"]
        is progress["last_poll_at"]
        is None
    )
    detail = detail_response(
        monitor_queries(root).detail.execute(DetailRequest("TASK-1", run.name))
    )
    assert detail["lifecycle"] == progress
    assert detail["state"] == "Stopped - reconcile"
    for hidden in (
        "assignment_digest",
        "pins",
        "session",
        SESSION,
        "/synthetic/worktree",
        "prompt_sha256",
    ):
        assert hidden not in json.dumps(row)


@pytest.mark.parametrize(
    "damage",
    [
        "version",
        "extra",
        "phase",
        "outcome",
        "handoff",
        "decision",
        "repo",
        "task",
        "branch",
        "run",
        "base",
        "head",
        "session",
        "exit",
        "dirty",
        "digest",
        "pins",
        "timestamp",
        "naive",
        "partial",
        "duplicate",
        "terminal-proof",
        "boolean-pr",
        "boolean-exit",
        "extra-binding",
    ],
)
def test_malformed_or_conflicting_evidence_fails_closed(observed, damage):
    root, run, save = observed
    value = save("complete", "PASS", "READY_FOR_TL_REVIEW")
    bound = value["binding"]
    request = bound["request"]
    meta = json.loads((run / "invocation.json").read_text())
    outcome = json.loads((run / "outcome.json").read_text())
    if damage == "version":
        value["version"] = True
    elif damage == "extra":
        value["extra"] = "secret"
    elif damage == "phase":
        value["observation"]["phase"] = "polling"
    elif damage == "outcome":
        value["observation"]["decision"]["outcome"] = "UNKNOWN"
    elif damage == "handoff":
        value["observation"]["handoff"]["event"] = "CI_FAILED"
    elif damage == "decision":
        value["observation"]["handoff"]["decision"]["reason"] = "Different"
    elif damage == "repo":
        request["binding"]["repository"] = "evil.invalid/x"
    elif damage == "task":
        request["binding"]["task"] = "OTHER"
    elif damage == "branch":
        request["binding"]["branch"] = "codex/other"
    elif damage == "run":
        request["binding"]["invocation"] = "run-000002"
    elif damage == "base":
        request["base"] = "9" * 40
    elif damage == "head":
        outcome["worktree_after"]["head"] = "9" * 40
    elif damage == "session":
        meta["session"] = "another-session"
    elif damage == "exit":
        outcome["exit_code"] = 1
    elif damage == "dirty":
        outcome["worktree_after"]["dirty"] = True
    elif damage == "digest":
        bound["assignment_digest"] = "9" * 64
    elif damage == "pins":
        bound["pins"]["workflow_id"] = True
    elif damage == "timestamp":
        value["timestamp"] = "2025-01-01T00:00:00+00:00"
    elif damage == "naive":
        value["timestamp"] = "2026-01-01T00:02:00"
    elif damage == "terminal-proof":
        for item in (
            value["observation"]["decision"],
            value["observation"]["handoff"]["decision"],
        ):
            item["tested_merge"] = None
    elif damage == "boolean-pr":
        request["pr"] = True
    elif damage == "boolean-exit":
        outcome["exit_code"] = False
    elif damage == "extra-binding":
        request["binding"]["extra"] = "secret"
    write(run, "invocation.json", meta)
    write(run, "outcome.json", outcome)
    write(run, "ci-handoff-observation.json", value)
    path = run / "ci-handoff-observation.json"
    if damage == "partial":
        path.write_text('{"version":')
    elif damage == "duplicate":
        path.write_text('{"version":0,' + json.dumps(value)[1:])
    progress = projection(root)["lifecycle"]
    assert progress["status"] == "Unknown / Reconcile"
    assert (
        progress["ci_outcome"]
        is progress["handoff"]
        is progress["pr_url"]
        is progress["head"]
        is None
    )


@pytest.mark.parametrize(
    "damage", ["oversize", "public", "symlink", "dangling", "hardlink", "fifo"]
)
def test_observation_reads_are_bounded_private_and_read_only(
    observed, tmp_path, damage
):
    root, run, _save = observed
    path = run / "ci-handoff-observation.json"
    if damage == "oversize":
        path.write_bytes(b"x" * (16 * 1024 + 1))
    elif damage == "public":
        path.chmod(0o644)
    elif damage in ("symlink", "dangling"):
        target = tmp_path / "outside"
        if damage == "symlink":
            path.rename(target)
        else:
            path.unlink()
        path.symlink_to(target)
    elif damage == "hardlink":
        os.link(path, tmp_path / "outside")
    else:
        path.unlink()
        os.mkfifo(path, mode=0o600)
    assert projection(root)["lifecycle"]["status"] == "Unknown / Reconcile"
    assert not (root / "registry.lock").exists()
    assert not (run.parent / "lock").exists()


@pytest.mark.parametrize("newer", ["legacy", "missing", "malformed", "unsafe"])
def test_latest_never_falls_back_to_previous_pass(observed, newer):
    root, run, save = observed
    save("complete", "PASS", "READY_FOR_TL_REVIEW")
    next_run = run.parent / "run-000002"
    next_run.mkdir(mode=0o700)
    meta = json.loads((run / "invocation.json").read_text())
    meta.update(invocation=next_run.name, started_at="2026-01-02T00:00:00+00:00")
    if newer != "missing":
        write(next_run, "invocation.json", meta)
    if newer == "malformed":
        (next_run / "invocation.json").write_text("{")
    if newer == "unsafe":
        next_run.chmod(0o755)
    rows = monitor_queries(root).history.execute()
    old = next(row for row in rows if row.run == run.name)
    assert old.latest is False
    assert not any(row.latest and row.lifecycle.ci_outcome == "PASS" for row in rows)
    if newer == "legacy":
        assert next(row for row in rows if row.latest).lifecycle.status == "Unknown"


def test_overview_has_no_logs_or_writer_calls_and_recovery_has_no_cache(
    observed, monkeypatch
):
    root, _run, save = observed
    opened = []
    original = reader.read_private

    def small_only(path, limit, **kwargs):
        opened.append(Path(path).name)
        assert Path(path).name in {
            "invocation.json",
            "outcome.json",
            "ci-handoff-observation.json",
        }
        return original(path, limit, **kwargs)

    monkeypatch.setattr(reader, "read_private", small_only)
    save("incomplete", "TIMEOUT")
    assert projection(root)["lifecycle"]["ci_outcome"] == "TIMEOUT"
    save("complete", "PASS", "READY_FOR_TL_REVIEW")
    assert projection(root)["lifecycle"]["handoff"] == "READY_FOR_TL_REVIEW"
    assert set(opened) == {
        "invocation.json",
        "outcome.json",
        "ci-handoff-observation.json",
    }


def test_legacy_exit_and_agent_claims_cannot_establish_task_success(registry):
    root, run = registry
    (run / "events.jsonl").write_text(
        '{"type":"item.completed","item":{"type":"agent_message","text":"CI PASS all checks ready merged"}}\n'
    )
    row = projection(root)
    assert row["lifecycle"]["status"] == "Unknown"
    assert row["lifecycle"]["ci_outcome"] is None


def test_four_workers_bounded_pending_and_deterministic_order(registry, monkeypatch):
    root, run = registry
    for number in range(2, 13):
        clone = run.parent / f"run-{number:06d}"
        shutil.copytree(run, clone)
        meta = json.loads((clone / "invocation.json").read_text())
        meta["invocation"] = clone.name
        write(clone, "invocation.json", meta)
    barrier = threading.Barrier(4)
    lock = threading.Lock()
    active = maximum = pending = maximum_pending = 0
    original_overview, executor_type = reader.overview, reader.ThreadPoolExecutor

    def job(*args):
        nonlocal active, maximum
        with lock:
            active += 1
            maximum = max(active, maximum)
        try:
            barrier.wait(timeout=5)
            return original_overview(*args)
        finally:
            with lock:
                active -= 1

    class Executor(executor_type):
        def submit(self, *args, **kwargs):
            nonlocal pending, maximum_pending
            with lock:
                pending += 1
                maximum_pending = max(pending, maximum_pending)
            future = super().submit(*args, **kwargs)

            def done(_):
                nonlocal pending
                with lock:
                    pending -= 1

            future.add_done_callback(done)
            return future

    monkeypatch.setattr(reader, "overview", job)
    monkeypatch.setattr(reader, "ThreadPoolExecutor", Executor)
    rows = HistoryQuery(reader.BoundedMonitorReader(root)).execute()
    assert maximum == maximum_pending == 4
    assert [row.run for row in rows] == [
        f"run-{number:06d}" for number in range(12, 0, -1)
    ]
    assert [row.run for row in rows if row.latest] == ["run-000012"]


def test_changed_outcome_during_projection_cannot_show_pass(observed, monkeypatch):
    root, run, save = observed
    save("complete", "PASS", "READY_FOR_TL_REVIEW")
    original = reader.lifecycle

    def change(*args):
        result = original(*args)
        outcome = json.loads((run / "outcome.json").read_text())
        outcome["worktree_after"]["head"] = "9" * 40
        write(run, "outcome.json", outcome)
        return result

    monkeypatch.setattr(reader, "lifecycle", change)
    assert projection(root)["lifecycle"]["status"] == "Unknown / Reconcile"


def test_handoff_blocker_is_sanitized_and_no_raw_binding_is_exposed(observed):
    root, run, save = observed
    value = save("complete", "FAIL", "CI_FAILED")
    value["observation"]["handoff"]["reason"] = (
        "API_KEY=SYNTHETIC_VALUE <svg onload=alert(1)>"
    )
    write(run, "ci-handoff-observation.json", value)
    reason = projection(root)["lifecycle"]["reason"]
    assert "SYNTHETIC_VALUE" not in reason
    assert "[redacted]" in reason


def test_ui_lazy_activity_safe_text_links_and_serial_refresh(observed):
    # Execute the shipped JS with a small DOM and fetch boundary, not a source
    # substring test. No browser build, network, service or dependency is added.
    root, run, save = observed
    save("complete", "PASS", "READY_FOR_TL_REVIEW")
    row = projection(root)
    detail = detail_response(
        monitor_queries(root).detail.execute(DetailRequest("TASK-1", run.name, True))
    )
    script = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
class Element {
  constructor() { this.children = []; this.value = ''; this.open = false; this.listeners = {}; }
  append(...nodes) { this.children.push(...nodes); if (!this.value && nodes[0]?.value) this.value = nodes[0].value; }
  replaceChildren() { this.children = []; this.value = ''; this.textContent = ''; }
  addEventListener(event, fn) { this.listeners[event] = fn; }
  set innerHTML(_) { throw Error('Unsafe HTML sink'); }
}
const elements = Object.fromEntries(['run','summary','log','view','overview','lifecycle','activity-panel'].map(key => ['#'+key,new Element()]));
elements['#view'].value = 'activity';
let requests = [], active = 0, maximum = 0, release;
const context = {
  document: {querySelector: key => elements[key], createElement: () => new Element()},
  URLSearchParams, setTimeout: () => {},
  fetch: async path => {
    requests.push(path); maximum = Math.max(maximum, ++active);
    if (release === 'hold') await new Promise(resolve => { release = resolve; });
    --active;
    return {ok:true, json:async () => path === '/api/history' ? [ROW] : DETAIL};
  }
};
vm.runInNewContext(SOURCE, context);
const tick = () => new Promise(resolve => setImmediate(resolve));
(async () => {
  await tick();
  assert.equal(requests.length, 2);
  assert.equal(requests[1].includes('view=activity'), false);
  assert.match(elements['#summary'].textContent, /Process: Stopped/);
  assert.match(elements['#overview'].children[0].textContent, /Ready for TL review \(recorded\)/);
  assert.match(elements['#lifecycle'].children[0].textContent, /Required job conclusions \/ exact CI wait \/ last polling: Unknown/);
  assert.equal(elements['#lifecycle'].children[1].href, ROW.lifecycle.pr_url);
  elements['#activity-panel'].open = true;
  await context.refresh();
  assert.match(requests.at(-1), /view=activity/);
  assert.ok(elements['#log'].children.length > 0);
  elements['#view'].value = 'events';
  await context.refresh();
  assert.equal(requests.at(-1).includes('view=activity'), false);
  release = 'hold';
  const first = context.refresh();
  await tick();
  const count = requests.length;
  await context.refresh();
  assert.equal(requests.length, count);
  release();
  await first;
  assert.equal(maximum, 1);
  const malicious = {...DETAIL, lifecycle:{...DETAIL.lifecycle, pr_url:'javascript:alert(1)',reason:'<img src=x onerror=alert(1)>'}};
  context.renderLifecycle(malicious);
  assert.equal(elements['#lifecycle'].children.length, 1);
  assert.match(elements['#lifecycle'].children[0].textContent, /<img src=x/);
  context.renderOverview([{...ROW,latest:false}]);
  assert.match(elements['#overview'].children[0].textContent, /Latest invocation unavailable \/ Reconcile/);
  console.log('UI PASS: lazy activity, safe text/links, serialized refresh, lifecycle mapping');
})().catch(error => {console.error(error);process.exitCode=1;});
"""
    script = (
        "const ROW = "
        + json.dumps(row)
        + ";\nconst DETAIL = "
        + json.dumps(detail)
        + ";\nconst SOURCE = "
        + json.dumps(ASSETS["/monitor.js"][0].decode())
        + ";\n"
        + script
    )
    completed = subprocess.run(
        ["node"],
        input=script,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
        env={"PATH": os.environ["PATH"]},
    )
    assert completed.returncode == 0, completed.stderr
    assert "UI PASS" in completed.stdout


def test_reason_cannot_echo_private_binding_or_pins(observed):
    root, run, save = observed
    value = save("complete", "PASS", "READY_FOR_TL_REVIEW")
    value["observation"]["handoff"]["reason"] = (
        SESSION + " " + value["binding"]["assignment_digest"] + " /synthetic/worktree"
    )
    write(run, "ci-handoff-observation.json", value)
    progress = projection(root)["lifecycle"]
    assert progress["status"] == "Ready for TL review (recorded)"
    for private in (
        SESSION,
        value["binding"]["assignment_digest"],
        "/synthetic/worktree",
    ):
        assert private not in progress["reason"]
