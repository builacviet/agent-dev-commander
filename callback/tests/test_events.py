from __future__ import annotations

import pytest

from callback.emitter import synthetic_event
from callback.events import EventQueue, InvalidEvent, validate_event


def test_synthetic_200_event_is_valid_and_deterministic() -> None:
    event = synthetic_event("READY_FOR_TL_REVIEW")

    assert event == synthetic_event("READY_FOR_TL_REVIEW")
    assert event["pr"] == 200
    assert event["repository"] == "builacviet/agent-workflow"
    assert event["task_id"] == "R2-CLEAN-07C3F2B"
    assert validate_event(event) == event


def test_accepts_bounded_multi_segment_task_ids_for_allowed_repositories() -> None:
    event = synthetic_event("BLOCKED") | {
        "repository": "builacviet/agent-dev-commander",
        "task_id": "CALLBACK-01-ROUND-2",
    }

    assert validate_event(event) == event


@pytest.mark.parametrize(
    "change",
    [
        {"status": "RUN_COMMAND"},
        {"repository": "someone/else"},
        {"repository": []},
        {"task_id": "CALLBACK-01-ROUND-2-EXTRA-SEGMENT"},
        {"task_id": "CALLBACK-01-" + "A" * 48},
        {"pr": True},
        {"sha": "../../etc/passwd"},
        {"url": "https://example.invalid"},
        {"version": True},
    ],
)
def test_rejects_untrusted_or_unknown_fields(change: dict[str, object]) -> None:
    event = synthetic_event("BLOCKED") | change

    with pytest.raises(InvalidEvent):
        validate_event(event)


def test_queue_deduplicates_and_bounds_recent_events() -> None:
    queue = EventQueue()
    event = synthetic_event("READY_FOR_TL_REVIEW")

    assert queue.add(event)
    assert not queue.add(event)
    assert len(queue.snapshot()) == 1

    for index in range(40):
        queue.add(event | {"event_id": f"event-{index}"})
    assert len(queue.snapshot()) == 32
    assert queue.snapshot()[0]["event_id"] == "event-8"
