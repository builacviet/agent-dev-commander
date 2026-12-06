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
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path

from commander.application.ci_handoff.evidence import (
    Binding,
    EvidenceUnavailable,
    HandoffRequest,
)
from commander.application.ci_handoff.policy import validate_request
from commander.application.ci_handoff.post_exit import HandoffPins, validate_pins
from commander.application.monitor.queries import (
    ActivityRow,
    DetailEvidence,
    DetailRequest,
    Lifecycle,
    Metadata,
    MonitorEvent,
    recorded_lifecycle,
    validate_selection,
)
from commander.infrastructure.ci_handoff import decode_json
from commander.infrastructure.ci_handoff.journal import FileObservationStore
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
    try:
        value = decode_json(data)
    except EvidenceUnavailable:
        raise ValueError("invalid record") from None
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


def metadata_value(value: dict, run: Path, task: str) -> Metadata:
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


def inventory(task: Path) -> tuple[str, ...]:
    entries = list(islice(task.iterdir(), 1001))
    if len(entries) > 1000:
        raise ValueError("inventory limit exceeded")
    names = sorted(entry.name for entry in entries if entry.name.startswith("run-"))
    if any(not RUN.fullmatch(name) for name in names):
        raise ValueError("invalid inventory")
    return tuple(names)


def reconcile_latest(meta: Metadata, task: Path, expected: tuple[str, ...]) -> Metadata:
    if not meta.latest:
        return meta
    try:
        unchanged = private_dir(task) and inventory(task) == expected
    except (OSError, ValueError):
        unchanged = False
    if unchanged:
        return meta
    return replace(
        meta,
        latest=False,
        lifecycle=Lifecycle(
            status="Unknown / Reconcile", reason="Task inventory changed during read"
        ),
    )


def lifecycle(
    run: Path, meta: dict, outcome: dict, started: datetime | None
) -> Lifecycle:
    """Validate the v1 sibling without entering a writer, lock or event reader.

    The producer's pure decoder owns phase/decision/handoff consistency. The
    Monitor checks the binding against small invocation/outcome records only;
    it cannot independently authenticate checks, sessions from logs or providers.
    """
    try:
        raw, _ = read_private(run / "ci-handoff-observation.json", 16 * 1024)
    except FileNotFoundError:
        if (run / "ci-handoff-observation.json").is_symlink():
            raise ValueError("unsafe observation") from None
        return Lifecycle()
    try:
        value = decode_json(raw)
        if (
            type(value) is not dict
            or set(value) != {"version", "binding", "observation", "timestamp"}
            or type(value["version"]) is not int
            or value["version"] != 1
        ):
            raise ValueError
        bound = value["binding"]
        if type(bound) is not dict or set(bound) != {
            "request",
            "assignment_digest",
            "pins",
        }:
            raise ValueError
        request_value = bound["request"]
        if type(request_value) is not dict or set(request_value) != {
            "binding",
            "pr",
            "head",
            "base",
        }:
            raise ValueError
        request = HandoffRequest(
            **{**request_value, "binding": Binding(**request_value["binding"])}
        )
        validate_request(request)
        validate_pins(HandoffPins(**bound["pins"]))
        binding = request.binding
        if (
            (
                binding.task,
                binding.repository,
                binding.branch,
                binding.invocation,
                request.base,
            )
            != (
                meta.get("task"),
                meta.get("repository"),
                meta.get("branch"),
                run.name,
                meta.get("base"),
            )
            or ("session" in meta and meta["session"] != binding.session)
            or type(outcome.get("exit_code")) is not int
            or outcome["exit_code"] != 0
            or type(outcome.get("worktree_after")) is not dict
            or outcome["worktree_after"].get("head") != request.head
            or outcome["worktree_after"].get("dirty") is not False
        ):
            raise ValueError
        # The exact producer digest covers the assignment fields, without
        # exposing the assignment, digest, pins or session to HTTP consumers.
        keys = (
            "task",
            "repository",
            "base",
            "branch",
            "worktree",
            "model",
            "effort",
            "network",
            "reviewer",
            "operation",
            "prompt_sha256",
        )
        assignment = {
            "binding": {key: meta[key] for key in keys},
            "session": meta.get("session"),
            "prior_invocation": meta.get("prior_invocation"),
        }
        digest = hashlib.sha256(
            json.dumps(assignment, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        if bound["assignment_digest"] != digest:
            raise ValueError
        observation = FileObservationStore._decode(value["observation"])
        if observation.decision.outcome.value in {"PASS", "FAIL"} and any(
            item is None
            for item in (
                observation.decision.run_id,
                observation.decision.attempt,
                observation.decision.tested_merge,
            )
        ):
            raise ValueError
        observed = timestamp(value["timestamp"])
        ended = timestamp(outcome.get("ended_at"))
        if not started or not ended or not observed or not started <= ended <= observed:
            raise ValueError
        result = recorded_lifecycle(
            observation,
            observed,
            f"https://github.com/{binding.repository}/pull/{request.pr}",
            request.head,
        )
        reason = result.reason
        private_values = (
            binding.session,
            bound["assignment_digest"],
            meta.get("worktree"),
            meta.get("prompt_sha256"),
            meta.get("prior_invocation"),
            *bound["pins"].values(),
        )
        for private in private_values:
            if isinstance(private, str) and private:
                reason = reason.replace(private, "[redacted]")
        return replace(result, reason=display_text(reason, 256))
    except (ValueError, TypeError, KeyError, RecursionError, EvidenceUnavailable):
        return Lifecycle(
            status="Unknown / Reconcile",
            reason="Malformed or conflicting recorded evidence",
        )


def _overview_snapshot(
    run: Path, task: str, latest: bool
) -> tuple[Metadata, dict, dict] | None:
    try:
        value = record(run / "invocation.json")
        meta = metadata_value(value, run, task)
        outcome = optional_record(run / "outcome.json")
        try:
            progress = lifecycle(run, value, outcome, meta.started_at)
        except (OSError, ValueError, TypeError, RecursionError):
            progress = Lifecycle(
                status="Unknown / Reconcile", reason="Recorded evidence unavailable"
            )
        if (
            record(run / "invocation.json") != value
            or optional_record(run / "outcome.json") != outcome
        ):
            progress = Lifecycle(
                status="Unknown / Reconcile", reason="Invocation changed during read"
            )
        return (
            replace(
                meta,
                latest=latest,
                lifecycle=progress,
                invocation_state="Stopped - reconcile"
                if type(outcome.get("exit_code")) is int
                else "Unknown - reconcile",
            ),
            value,
            outcome,
        )
    except (OSError, ValueError, TypeError, RecursionError):
        return None


def overview(run: Path, task: str, latest: bool) -> Metadata | None:
    snapshot = _overview_snapshot(run, task, latest)
    return snapshot[0] if snapshot is not None else None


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

        inventories = {}

        def jobs():
            for task in sorted(self.root.iterdir()):
                if not TASK.fullmatch(task.name) or not private_dir(task):
                    continue
                try:
                    names = inventory(task)
                except (OSError, ValueError):
                    continue
                inventories[task.name] = names
                for name in names:
                    run = task / name
                    if private_dir(run):
                        yield run, task.name, name == names[-1]

        rows = []
        pending = iter(jobs())
        # Submit at most four independent records at once, including queued
        # work. Application and HTTP remain synchronous; no persistent pool.
        with ThreadPoolExecutor(max_workers=4) as executor:
            while batch := tuple(islice(pending, 4)):
                futures = [executor.submit(overview, *job) for job in batch]
                rows.extend(
                    row for future in futures if (row := future.result()) is not None
                )
        # Recheck after every worker has completed, including later batches.
        # A changed/unreadable inventory cannot leave an older PASS as latest.
        return tuple(
            reconcile_latest(row, self.root / row.task, inventories[row.task])
            for row in rows
        )

    def read_detail(self, request: DetailRequest) -> DetailEvidence:
        validate_selection(request)
        run = self.root / request.task / request.run
        if not all(private_dir(path) for path in (self.root, run.parent, run)):
            raise ValueError("unsafe selection")
        names = inventory(run.parent)
        snapshot = _overview_snapshot(
            run, request.task, bool(names) and names[-1] == run.name
        )
        if snapshot is None:
            raise ValueError("invalid metadata")
        meta, metadata_snapshot, outcome_snapshot = snapshot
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
        evidence = DetailEvidence(
            meta,
            tuple(normalize_event(e, activity=request.activity) for e in events),
            partial,
            exit_code,
            live,
            timestamp(outcome.get("ended_at")),
            final_message(run) if request.activity and exit_code is not None else "",
        )
        # Telemetry/final reads can interleave with atomic invocation updates.
        # Keep the selected telemetry, but invalidate the lifecycle if its
        # exact metadata/outcome snapshot no longer agrees with the response.
        if (
            optional_record(run / "invocation.json") != metadata_snapshot
            or outcome != outcome_snapshot
            or optional_record(run / "outcome.json") != outcome_snapshot
        ):
            meta = replace(
                meta,
                lifecycle=Lifecycle(
                    status="Unknown / Reconcile",
                    reason="Invocation changed during detail read",
                ),
            )
        return replace(evidence, metadata=reconcile_latest(meta, run.parent, names))
