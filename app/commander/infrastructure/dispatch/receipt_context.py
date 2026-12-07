"""Layer: Infrastructure.
Responsibility: Resolve exact receipt identifiers from private dispatch records.
Dependencies: dispatch evidence readers and standard library.
"""

import re
from pathlib import Path

from commander.application.dispatch.evidence import ReadRefusal
from commander.infrastructure.dispatch.invocation_reader import events, read_json


def receipt_context(root: Path, task: str, invocation: str) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}", task) or not re.fullmatch(
        r"run-[0-9]{6}", invocation
    ):
        raise ReadRefusal("Invalid invocation identity")
    run = root / task / invocation
    if run.resolve() != run.absolute():
        raise ReadRefusal("Invalid invocation path")
    meta = read_json(run / "invocation.json")
    pins = read_json(run / "receipt-pins.json")
    items, malformed = events(run / "events.jsonl")
    threads = [
        item.get("thread_id") for item in items if item["type"] == "thread.started"
    ]
    uuid = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
    if (
        malformed
        or len(threads) != 1
        or not isinstance(threads[0], str)
        or not re.fullmatch(uuid, threads[0])
        or meta.get("task") != task
        or meta.get("invocation") != invocation
        or meta.get("operation") not in ("start", "resume")
        or (meta.get("operation") == "start" and "session" in meta)
        or (meta.get("operation") == "resume" and meta.get("session") != threads[0])
        or set(pins) != {"page", "revision"}
        or not isinstance(pins.get("page"), str)
        or not re.fullmatch(uuid, pins["page"])
        or not isinstance(pins.get("revision"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", pins["revision"])
        or any(
            not isinstance(meta.get(k), str) or not meta[k]
            for k in ("repository", "branch", "base")
        )
        or not re.fullmatch(r"[0-9a-f]{40}", meta["base"])
    ):
        raise ReadRefusal("Receipt context requires reconciliation")
    return {
        "task": task,
        "repository": meta["repository"],
        "branch": meta["branch"],
        "approved_base": meta["base"],
        "session": threads[0],
        "invocation": invocation,
        "page": pins["page"],
        "revision": pins["revision"],
    }
