"""State queries and lifecycle evidence interpretation."""

import re
from pathlib import Path

from commander.application.dispatch_contracts import (
    IDispatchRuntime,
    IDispatchState,
    InvocationEvidence,
    IPrivateStateReader,
)
from commander.application.telemetry import change_evidence


def interpret(evidence: InvocationEvidence) -> dict:
    meta, ev = evidence.metadata, evidence.events
    malformed, outcome, live = evidence.malformed, evidence.outcome, evidence.live
    threads = [e.get("thread_id") for e in ev if e["type"] == "thread.started"]
    valid_thread = (
        len(threads) == 1
        and isinstance(threads[0], str)
        and bool(
            re.fullmatch(
                r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
                threads[0],
            )
        )
    )
    if meta.get("session") and threads != [meta["session"]]:
        valid_thread = False
    starts = sum(e["type"] == "turn.started" for e in ev)
    types = [e["type"] for e in ev]
    ordered = (
        valid_thread
        and starts == 1
        and types.index("thread.started") < types.index("turn.started")
    )
    ends = [e["type"] for e in ev if e["type"] in ("turn.completed", "turn.failed")]
    progress = ordered and any(
        kind in ("item.started", "item.updated", "item.completed")
        for kind in types[types.index("turn.started") + 1 :]
    )
    if live and ordered and progress and not ends and not malformed:
        state = "RUNNING"
    elif live:
        state = "STARTING_OR_AMBIGUOUS"
    elif (
        outcome
        and ordered
        and len(ends) == 1
        and not malformed
        and types.index(ends[0]) > types.index("turn.started")
    ):
        state = "STOPPED_RECONCILE"
    else:
        state = "AMBIGUOUS_RECONCILE"
    return {
        "state": state,
        "session": threads[0] if valid_thread else None,
        "events": ev,
        "malformed": malformed,
        "outcome": outcome,
        "metadata": meta,
        "change_evidence": change_evidence(
            meta.get("worktree_before"),
            outcome.get("worktree_after") if outcome else None,
        ),
    }


class StateQueries:
    """Shared state reads and interpretation, with concrete readers injected."""

    def __init__(
        self,
        state: IDispatchState,
        private: IPrivateStateReader,
        runtime: IDispatchRuntime,
    ):
        self.state = state
        self.private = private
        self.runtime = runtime

    def inspect(self, run: Path) -> dict:
        return interpret(self.state.evidence(run))

    def private_dir(self, path: Path) -> bool:
        return self.private.private_dir(path)

    def read_private(
        self, path: Path, limit: int, *, tail: bool = False
    ) -> tuple[bytes, bool]:
        return self.private.read_private(path, limit, tail=tail)

    def record(self, path: Path) -> dict:
        return self.private.record(path)

    def process_identity(self, pid: int) -> str | None:
        return self.runtime.process_identity(pid)
