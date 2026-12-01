"""Validation and bounded in-memory delivery for callback events."""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Mapping
from typing import Any

REPOSITORIES = frozenset(
    {"builacviet/agent-dev-commander", "builacviet/agent-workflow"}
)
STATUSES = frozenset({"READY_FOR_TL_REVIEW", "BLOCKED"})
MAX_EVENTS = 32
MAX_SEEN_IDS = 256

_EVENT_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_TASK_ID = re.compile(r"^[A-Z][A-Z0-9]{0,15}(?:-[A-Z0-9]{1,16}){1,4}$")
_SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SHA = re.compile(r"^[0-9a-f]{40}$")
_REQUIRED_KEYS = frozenset(
    {"version", "event_id", "task_id", "session_id", "repository", "status"}
)
_OPTIONAL_KEYS = frozenset({"pr", "sha"})


class InvalidEvent(ValueError):
    """Raised when an event is outside the explicitly supported schema."""


def validate_event(value: Any) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise InvalidEvent("event must be an object")
    keys = frozenset(value)
    if not _REQUIRED_KEYS <= keys or keys - _REQUIRED_KEYS - _OPTIONAL_KEYS:
        raise InvalidEvent("event has missing or unknown fields")

    event = dict(value)
    if type(event["version"]) is not int or event["version"] != 1:
        raise InvalidEvent("unsupported event version")
    if not isinstance(event["event_id"], str) or not _EVENT_ID.fullmatch(
        event["event_id"]
    ):
        raise InvalidEvent("invalid event id")
    if (
        not isinstance(event["task_id"], str)
        or len(event["task_id"]) > 64
        or not _TASK_ID.fullmatch(event["task_id"])
    ):
        raise InvalidEvent("invalid task id")
    if not isinstance(event["session_id"], str) or not _SESSION_ID.fullmatch(
        event["session_id"]
    ):
        raise InvalidEvent("invalid session id")
    if (
        not isinstance(event["repository"], str)
        or event["repository"] not in REPOSITORIES
    ):
        raise InvalidEvent("unexpected repository")
    if not isinstance(event["status"], str) or event["status"] not in STATUSES:
        raise InvalidEvent("unsupported status")
    if "pr" in event and (
        type(event["pr"]) is not int or not 1 <= event["pr"] <= 9_999_999
    ):
        raise InvalidEvent("invalid pull request number")
    if "sha" in event and (
        not isinstance(event["sha"], str) or not _SHA.fullmatch(event["sha"])
    ):
        raise InvalidEvent("invalid commit sha")
    return event


class EventQueue:
    """Keep a small recent event window and deduplicate recently seen IDs."""

    def __init__(self) -> None:
        self._events: deque[dict[str, object]] = deque(maxlen=MAX_EVENTS)
        self._seen: deque[str] = deque(maxlen=MAX_SEEN_IDS)
        self._seen_set: set[str] = set()

    def add(self, value: Any) -> bool:
        event = validate_event(value)
        event_id = event["event_id"]
        if event_id in self._seen_set:
            return False
        if len(self._seen) == self._seen.maxlen:
            self._seen_set.discard(self._seen[0])
        self._seen.append(event_id)
        self._seen_set.add(event_id)
        self._events.append(event)
        return True

    def snapshot(self) -> list[dict[str, object]]:
        return [dict(event) for event in self._events]
