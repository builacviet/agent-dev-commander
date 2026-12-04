"""Layer: Infrastructure.
Responsibility: Bounded private registry I/O and safe evidence normalization.
Dependencies: application monitor contracts, shared dispatch normalization and standard library.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from commander.application.monitor.queries import (
    ActivityRow,
    DetailEvidence,
    DetailRequest,
    Metadata,
    MonitorEvent,
    validate_selection,
)
from commander.infrastructure.dispatch.invocation_reader import (
    event_evidence,
    process_identity,
)

TASK = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}")
RUN = re.compile(r"run-[0-9]{6}")
EFFORTS = {"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"}
EVENTS = {
    "thread.started",
    "turn.started",
    "item.started",
    "item.updated",
    "item.completed",
    "turn.completed",
    "turn.failed",
    "error",
}
ITEMS = {
    "command_execution",
    "agent_message",
    "reasoning",
    "file_change",
    "mcp_tool_call",
    "web_search",
    "todo_list",
}
LOG_LIMIT = 2 * 1024 * 1024
RECORD_LIMIT = 32 * 1024


TEXT_LIMIT = 8_000

# Best effort only; arbitrary secrets can still appear in local log text.
SECRET_PATTERNS = (
    re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"
    ),
    re.compile(
        r"\b(?:gh[pousr]_[A-Za-z0-9_]{16,}|github_pat_[A-Za-z0-9_]{16,}|sk-[A-Za-z0-9_-]{16,})\b"
    ),
    re.compile(r"""(?i)\bbearer[ \t]+[^\s'"]+"""),
    re.compile(
        r"""(?i)\b(?:[A-Za-z0-9_]*(?:token|api_key|password|secret|private_key))["']?\s*[:=]\s*(?:"[^"\n]*"|'[^'\n]*'|[^\s,;]+)"""
    ),
)


def display_text(value: object, limit: int = TEXT_LIMIT) -> str:
    if not isinstance(value, str):
        return ""
    for pattern in SECRET_PATTERNS:
        value = pattern.sub("[redacted]", value)
    value = "".join(char for char in value if char.isprintable() or char in "\n\t")
    if len(value) > limit:
        return value[:limit] + "\n… [display truncated]"
    return value


def private_dir(path: Path) -> bool:
    try:
        info = path.lstat()
        return (
            path.absolute() == path.resolve()
            and stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.getuid()
            and not info.st_mode & 0o077
        )
    except (OSError, RuntimeError):
        return False


def read_private(path: Path, limit: int, *, tail: bool = False) -> tuple[bytes, bool]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or info.st_nlink != 1
        ):
            raise ValueError("unsafe record")
        truncated = info.st_size > limit
        if truncated and not tail:
            raise ValueError("record too large")
        if truncated:
            stream.seek(info.st_size - limit)
        data = stream.read(limit + 1)
        if len(data) > limit:
            if not tail:
                raise ValueError("record too large")
            data = data[:limit]
            truncated = True
        if tail and info.st_size > limit:
            data = data.partition(b"\n")[2]
        return data, truncated


def record(path: Path) -> dict:
    data, _ = read_private(path, RECORD_LIMIT)
    value = json.loads(data)
    if not isinstance(value, dict):
        raise TypeError("invalid record")
    return value


def timestamp(value: object) -> datetime | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        result = datetime.fromisoformat(value)
        return result.astimezone(UTC) if result.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def metadata(run: Path, task: str) -> Metadata:
    value = record(run / "invocation.json")
    if value.get("task") != task or value.get("invocation") != run.name:
        raise ValueError("record identity mismatch")
    started = timestamp(value.get("started_at"))
    model, effort = value.get("model"), value.get("effort")
    return Metadata(
        task,
        run.name,
        model
        if isinstance(model, str)
        and TASK.fullmatch(model)
        and model.startswith(("gpt-", "o1", "o3", "o4"))
        else "unknown",
        effort if isinstance(effort, str) and effort in EFFORTS else "unknown",
        started,
    )


def read_events(run: Path) -> tuple[list[dict], bool]:
    try:
        data, partial = read_private(run / "events.jsonl", LOG_LIMIT, tail=True)
    except (OSError, ValueError):
        return [], True
    if data and not data.endswith(b"\n"):
        partial = True
        data = data.rpartition(b"\n")[0]
    events = []
    for line in data.splitlines():
        try:
            event = json.loads(line)
            if not isinstance(event, dict) or not isinstance(event.get("type"), str):
                raise TypeError("invalid event")
            events.append(event)
        except (ValueError, TypeError, RecursionError):
            partial = True
    return events, partial


def summarize_event(event: dict) -> str:
    kind = event["type"]
    if kind not in EVENTS:
        return "other event"
    item = event.get("item")
    if isinstance(item, dict):
        item_kind = item.get("type")
        if isinstance(item_kind, str) and item_kind in ITEMS:
            kind += " · " + item_kind
            code = item.get("exit_code")
            if type(code) is int and -255 <= code <= 255:
                kind += f" · exit {code}"
    return kind


def final_message(run: Path) -> str:
    try:
        data, partial = read_private(run / "final.txt", RECORD_LIMIT, tail=True)
    except (OSError, ValueError):
        return ""
    text = display_text(data.decode("utf-8", errors="replace"))
    return ("… [earlier final text omitted]\n" if partial else "") + text


def optional_record(path: Path) -> dict:
    try:
        return record(path)
    except (OSError, ValueError, TypeError, RecursionError):
        return {}


def normalize_event(event: dict, *, activity: bool = True) -> MonitorEvent:
    """Discard payloads and mask display text before crossing the trusted boundary."""
    telemetry = event_evidence(event)
    # Shared terminal equality semantics, without carrying raw JSON as a fingerprint.
    telemetry = replace(
        telemetry,
        kind=telemetry.kind if telemetry.kind in EVENTS else "other event",
        thread=None,
        fingerprint=hashlib.sha256(telemetry.fingerprint.encode()).hexdigest()
        if telemetry.fingerprint is not None
        else None,
    )
    kind = event["type"]
    item = event.get("item")
    tool_start = (
        kind == "item.started"
        and isinstance(item, dict)
        and item.get("type") in ("command_execution", "mcp_tool_call")
    )
    row = None
    identity = None
    if activity:
        if kind not in {
            "item.started",
            "item.updated",
            "item.completed",
        } or not isinstance(item, dict):
            if kind in {"turn.started", "turn.completed", "turn.failed", "error"}:
                row = ActivityRow("event", kind)
        else:
            item_kind = item.get("type")
            phase = kind.removeprefix("item.")
            if item_kind == "agent_message":
                row = ActivityRow("agent", display_text(item.get("text")))
            elif item_kind == "command_execution":
                code = item.get("exit_code")
                status = phase
                if type(code) is int and -255 <= code <= 255:
                    status += f" · exit {code}"
                row = ActivityRow(
                    "command",
                    display_text(item.get("command"), 2_000),
                    display_text(item.get("aggregated_output")),
                    status,
                )
            elif item_kind == "file_change":
                changes = item.get("changes")
                lines = []
                if isinstance(changes, list):
                    for change in changes[:50]:
                        if isinstance(change, dict):
                            path = display_text(change.get("path"), 500)
                            action = change.get("kind")
                            if path:
                                label = (
                                    action
                                    if action in ("add", "update", "delete")
                                    else "change"
                                )
                                lines.append(f"{label}: {path}")
                    if len(changes) > 50:
                        lines.append("… [file list truncated]")
                row = ActivityRow("file", display_text("\n".join(lines)), status=phase)
            item_id = item.get("id")
            if isinstance(item_id, str):
                identity = hashlib.sha256(
                    item_id.encode("utf-8", errors="surrogatepass")
                ).hexdigest()
    return MonitorEvent(telemetry, summarize_event(event), tool_start, row, identity)


class BoundedMonitorReader:
    def __init__(self, root: Path):
        self.root = root

    def read_history(self) -> tuple[Metadata, ...]:
        if not private_dir(self.root):
            return ()
        rows = []
        for task in self.root.iterdir():
            if not TASK.fullmatch(task.name) or not private_dir(task):
                continue
            for run in task.iterdir():
                if not RUN.fullmatch(run.name) or not private_dir(run):
                    continue
                try:
                    rows.append(metadata(run, task.name))
                except (OSError, ValueError, TypeError, RecursionError):
                    continue
        return tuple(rows)

    def read_detail(self, request: DetailRequest) -> DetailEvidence:
        validate_selection(request)
        run = self.root / request.task / request.run
        if not all(private_dir(path) for path in (self.root, run.parent, run)):
            raise ValueError("unsafe selection")
        meta = metadata(run, request.task)
        events, partial = read_events(run)
        outcome = optional_record(run / "outcome.json")
        code = outcome.get("exit_code")
        exit_code = code if type(code) is int and -255 <= code <= 255 else None
        process = optional_record(run / "process.json")
        pid, start = process.get("pid"), process.get("starttime")
        live = (
            not outcome
            and type(pid) is int
            and 0 < pid <= 2**31 - 1
            and isinstance(start, str)
            and start.isdecimal()
            and process_identity(pid) == start
        )
        return DetailEvidence(
            meta,
            tuple(normalize_event(e, activity=request.activity) for e in events),
            partial,
            exit_code,
            live,
            timestamp(outcome.get("ended_at")),
            final_message(run) if request.activity and exit_code is not None else "",
        )
