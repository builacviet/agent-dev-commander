"""Synthetic #200 event used only by the local bridge demo."""

from __future__ import annotations

from typing import Literal

from callback.events import REPOSITORY, STATUSES

DemoStatus = Literal["READY_FOR_TL_REVIEW", "BLOCKED"]


def synthetic_event(status: DemoStatus) -> dict[str, object]:
    if status not in STATUSES:
        raise ValueError("unsupported demo status")
    return {
        "version": 1,
        "event_id": f"synthetic-200-{status.lower().replace('_', '-')}",
        "task_id": "CALLBACK-01",
        "session_id": "synthetic-200",
        "repository": REPOSITORY,
        "status": status,
        "pr": 200,
    }
