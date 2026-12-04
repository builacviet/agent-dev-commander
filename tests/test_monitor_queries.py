from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from commander.application.dispatch.evidence import EventEvidence, UsageValues
from commander.application.monitor.queries import (
    ActivityRow,
    DetailEvidence,
    DetailQuery,
    DetailRequest,
    HistoryQuery,
    Metadata,
    MonitorEvent,
)

START = datetime(2026, 1, 1, tzinfo=UTC)
META = Metadata("TASK", "run-000001", "gpt-6.1-sol", "medium", START)


class Reader:
    def __init__(self, evidence=None, history=()):
        self.evidence = evidence
        self.history = history
        self.calls = []

    def read_detail(self, request):
        self.calls.append(request)
        return self.evidence

    def read_history(self):
        self.calls.append("history")
        return self.history


def event(kind, *, identity=None, row=None, usage=None):
    return MonitorEvent(
        EventEvidence(kind, None, identity, usage or UsageValues(), False),
        kind,
        False,
        row,
        identity,
    )


@pytest.mark.parametrize(
    "task,run,activity",
    [
        ("..", "run-000001", False),
        ("a/b", "run-000001", False),
        ("a" * 102, "run-000001", False),
        (None, "run-000001", False),
        ("TASK", "../run-000001", False),
        ("TASK", "run-1", False),
        ("TASK", None, False),
        ("TASK", "run-000001", "activity"),
    ],
)
def test_invalid_selection_precedes_reader(task, run, activity):
    reader = Reader()
    with pytest.raises(ValueError, match="invalid selection"):
        DetailQuery(reader).execute(DetailRequest(task, run, activity))
    assert reader.calls == []


def test_history_order_bound_and_stability():
    rows = tuple(
        replace(META, task=str(i), started_at=START + timedelta(seconds=i))
        for i in range(205)
    )
    reader = Reader(history=(replace(META, started_at=None), *rows))
    result = HistoryQuery(reader).execute()
    assert len(result) == 200
    assert [m.task for m in result] == [str(i) for i in range(204, 4, -1)]
    assert reader.calls == ["history"]
    assert (
        HistoryQuery(Reader(history=(META, replace(META, task="SECOND")))).execute()[0]
        == META
    )


@pytest.mark.parametrize(
    "partial,live,exit_code,state,duration",
    [
        (False, False, 0, "Stopped - reconcile", 60),
        (True, False, 0, "Unknown - reconcile", 60),
        (False, False, None, "Unknown - reconcile", None),
        (True, True, None, "Process active (not reconciled)", 120),
    ],
)
def test_observation_states_and_uncertainty(partial, live, exit_code, state, duration):
    evidence = DetailEvidence(
        META,
        (event("turn.completed", identity="one", usage=UsageValues(10, 2, 0, 4, 1)),),
        partial,
        exit_code,
        live,
        START + timedelta(seconds=60) if exit_code is not None else None,
    )
    reader = Reader(evidence)
    request = DetailRequest("TASK", META.run)
    result = DetailQuery(reader, now=lambda: START + timedelta(seconds=120)).execute(
        request
    )
    assert result.state == state
    assert result.duration_seconds == duration
    assert result.usage.input_tokens == (None if partial else 10)
    assert result.activity is None
    assert reader.calls == [request]


def test_activity_turn_scoping_snapshot_merge_final_and_duplicate_usage():
    terminal = event("turn.completed", identity="same", usage=UsageValues(10))
    events = (
        event("turn.started"),
        event(
            "item.started",
            identity="id",
            row=ActivityRow("command", "pytest", "", "started"),
        ),
        event(
            "item.completed",
            identity="id",
            row=ActivityRow("command", "", "passed", "completed · exit 0"),
        ),
        event("turn.started"),
        event(
            "item.completed",
            identity="id",
            row=ActivityRow("command", "other", "", "completed"),
        ),
        event("item.completed", identity="agent", row=ActivityRow("agent", "Done")),
        terminal,
        terminal,
    )
    evidence = DetailEvidence(
        META, events, False, 0, False, START - timedelta(seconds=1), "Done\n"
    )
    result = DetailQuery(Reader(evidence)).execute(
        DetailRequest("TASK", META.run, True)
    )
    assert result.activity == (
        ActivityRow("command", "pytest", "passed", "completed · exit 0"),
        ActivityRow("command", "other", "", "completed"),
        ActivityRow("final", "Done"),
    )
    assert result.duration_seconds == 0
    assert result.usage.input_tokens is None
    assert result.event_count == 8
