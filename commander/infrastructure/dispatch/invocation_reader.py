"""Layer: Infrastructure.
Responsibility: Read existing invocation records and probe existing process/lock identity.
Dependencies: application evidence contracts and standard library.
"""

import fcntl
import json
from pathlib import Path

from commander.application.dispatch.evidence import (
    EventEvidence,
    InvocationEvidence,
    ReadRefusal,
    TaskEvidence,
    UsageValues,
    WorktreeComparison,
)

Refusal = ReadRefusal


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Refusal("Missing or invalid record") from exc
    if not isinstance(value, dict):
        raise Refusal("Invalid record")
    return value


def events(path: Path) -> tuple[list[dict], bool]:
    result = []
    malformed = False
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return [], True
    for line in data.splitlines():
        try:
            item = json.loads(line)
            if not isinstance(item, dict) or not isinstance(item.get("type"), str):
                raise TypeError
            result.append(item)
        except (ValueError, TypeError, UnicodeDecodeError):
            malformed = True
    if data and not data.endswith(b"\n"):
        malformed = True
    return result, malformed


def process_identity(pid: int) -> str | None:
    try:
        # comm may contain spaces and parentheses; fields following its final ')' start at state.
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        if fields[0] == "Z":
            return None
        return fields[19]  # starttime, field 22
    except (OSError, IndexError):
        return None


def worktree_comparison(before: object, after: object) -> WorktreeComparison | None:
    if not isinstance(before, dict) or not isinstance(after, dict):
        return None
    # Compare stored revisions here so raw persistence values never reach application policy.
    return WorktreeComparison(
        bool(before.get("head")) and bool(after.get("head")),
        before.get("head") == after.get("head"),
        before.get("dirty") if type(before.get("dirty")) is bool else None,
        after.get("dirty") if type(after.get("dirty")) is bool else None,
    )


def event_evidence(event: dict) -> EventEvidence:
    kind = event["type"]
    thread = event.get("thread_id") if kind == "thread.started" else None
    thread = thread if isinstance(thread, str) else None
    # Only terminal records participate in telemetry deduplication. Item payloads
    # stay in the legacy read representation and never enter application evidence.
    if kind not in ("turn.completed", "turn.failed"):
        return EventEvidence(kind, thread, None, UsageValues(), False)
    usage = event.get("usage")
    valid = isinstance(usage, dict)
    keys = (
        "input_tokens",
        "cached_input_tokens",
        "cache_write_input_tokens",
        "output_tokens",
        "reasoning_output_tokens",
    )
    values = []
    for key in keys:
        value = usage.get(key) if valid else None
        values.append(value if type(value) is int and value >= 0 else None)
    return EventEvidence(
        kind,
        thread,
        json.dumps(event, sort_keys=True, separators=(",", ":")),
        UsageValues(*values),
        bool(set(usage) - set(keys)) if valid else False,
    )


def invocation_evidence(
    name: str, result: dict, *, live: bool = False
) -> InvocationEvidence:
    meta = result["metadata"]
    outcome = result.get("outcome")
    return InvocationEvidence(
        name,
        meta.get("model") if isinstance(meta.get("model"), str) else None,
        meta.get("effort") if isinstance(meta.get("effort"), str) else None,
        meta.get("session") if isinstance(meta.get("session"), str) else None,
        tuple(event_evidence(e) for e in result["events"]),
        bool(result["malformed"]),
        bool(live),
        bool(outcome),
        outcome.get("exit_code")
        if outcome and type(outcome.get("exit_code")) is int
        else None,
        worktree_comparison(
            meta.get("worktree_before"),
            outcome.get("worktree_after") if outcome else None,
        ),
        bool(meta.get("session")) and not isinstance(meta.get("session"), str),
    )


class FileInvocationReader:
    def __init__(self, root: Path):
        self.root = root
        # Transport-only compatibility values. The application reader port never
        # exposes these records; legacy CLI mapping preserves its permissive wire.
        self.legacy_records: dict[str, dict] = {}

    def read_run(self, run: Path) -> tuple[InvocationEvidence, dict]:
        meta = read_json(run / "invocation.json")
        ev, malformed = events(run / "events.jsonl")
        outcome = (
            read_json(run / "outcome.json") if (run / "outcome.json").exists() else None
        )
        # Retain the inherited-lock probe: PID alone never establishes liveness.
        live = False
        with (run.parent / "lock").open("a+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(lock, fcntl.LOCK_UN)
            except BlockingIOError:
                live = True
        process = (
            read_json(run / "process.json") if (run / "process.json").exists() else {}
        )
        pid = process.get("pid")
        live = (
            live
            and type(pid) is int
            and process.get("starttime") is not None
            and process_identity(pid) == process["starttime"]
        )
        raw = {
            "metadata": meta,
            "events": ev,
            "malformed": malformed,
            "outcome": outcome,
        }
        self.legacy_records[run.name] = {"metadata": meta, "outcome": outcome}
        return invocation_evidence(run.name, raw, live=live), raw

    def read_task(self, task: str) -> TaskEvidence:
        task_dir = self.root / task
        if self.root.resolve() != self.root.absolute() or not task_dir.is_dir():
            raise ReadRefusal("Task state unavailable")
        self.legacy_records.clear()
        runs = tuple(
            self.read_run(p)[0] for p in sorted(task_dir.glob("run-*")) if p.is_dir()
        )
        return TaskEvidence(str(task_dir), runs)
