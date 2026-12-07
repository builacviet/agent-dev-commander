"""Layer: Infrastructure.
Responsibility: Bounded read-only translation of existing invocation files.
Dependencies: CI evidence DTOs, CI read budget and standard library; no locks.
"""

import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path

from commander.application.ci_handoff.evidence import (
    Binding,
    EvidenceUnavailable,
    HandoffRequest,
    State,
)
from commander.application.dispatch.execution import ExecutionResult
from commander.application.dispatch.preflight import VerifiedAssignment
from commander.infrastructure.ci_handoff import (
    ReadBudget,
    decode_json,
    object_value,
    text,
)
from commander.infrastructure.dispatch.execution import authority_record


@dataclass(frozen=True)
class RegistryObservation:
    binding: Binding
    terminal: State
    exit_code: int | None
    head: str
    clean: bool
    latest: bool


class RegistryReader:
    def __init__(self, root: Path):
        self.root = root.absolute()

    def _read(self, path: Path, budget: ReadBudget) -> bytes:
        budget.remaining()
        try:
            if path.resolve(strict=True) != path or not stat.S_ISREG(
                path.stat().st_mode
            ):
                raise EvidenceUnavailable("Registry record is not a regular file")
            with path.open("rb") as stream:
                data = stream.read(1024 * 1024 + 1)
        except OSError:
            raise EvidenceUnavailable("Registry record unavailable") from None
        budget.charge(data, 1024 * 1024)
        return data

    def verify_assignment(
        self,
        request: HandoffRequest,
        assignment: VerifiedAssignment,
        budget: ReadBudget,
    ) -> None:
        path = (
            self.root
            / request.binding.task
            / request.binding.invocation
            / "invocation.json"
        )
        meta = object_value(decode_json(self._read(path, budget)))
        if any(
            type(meta.get(key)) is not type(value) or meta.get(key) != value
            for key, value in authority_record(assignment).items()
        ):
            raise EvidenceUnavailable("Invocation authority binding changed")
        if assignment.session is None and (
            "session" in meta or "prior_invocation" in meta
        ):
            raise EvidenceUnavailable("Unexpected resume authority")

    def read(self, request: HandoffRequest, budget: ReadBudget) -> RegistryObservation:
        binding = request.binding
        if not re.fullmatch(r"run-[0-9]{6}", binding.invocation):
            raise EvidenceUnavailable("Unsupported registry invocation")
        directory = self.root / binding.task
        try:
            if directory.resolve(strict=True) != directory:
                raise EvidenceUnavailable("Registry path traverses symlinks")
            # Bounded enumeration, including incomplete/newer invocations.
            names = []
            for entry in directory.iterdir():
                if len(names) >= 1000:
                    raise EvidenceUnavailable("Registry inventory limit exceeded")
                names.append(entry.name)
            runs = sorted(name for name in names if name.startswith("run-"))
            if any(not re.fullmatch(r"run-[0-9]{6}", name) for name in runs):
                raise EvidenceUnavailable("Malformed registry inventory")
        except OSError:
            raise EvidenceUnavailable("Registry inventory unavailable") from None
        run = directory / binding.invocation
        meta = object_value(decode_json(self._read(run / "invocation.json", budget)))
        outcome = object_value(decode_json(self._read(run / "outcome.json", budget)))
        if meta.get("base") != request.base:
            raise EvidenceUnavailable("Invocation base does not match observation")
        data = self._read(run / "events.jsonl", budget)
        if not data.endswith(b"\n"):
            raise EvidenceUnavailable("Incomplete registry events")
        events = [object_value(decode_json(line)) for line in data.splitlines()]
        sessions = {
            text(e.get("thread_id"))
            for e in events
            if e.get("type") == "thread.started"
        }
        if (
            len(sessions) != 1
            or meta.get("session", next(iter(sessions))) not in sessions
        ):
            raise EvidenceUnavailable("Ambiguous registry session")
        observed = Binding(
            text(meta.get("task")),
            text(meta.get("repository")),
            text(meta.get("branch")),
            next(iter(sessions)),
            text(meta.get("invocation")),
        )
        kinds = [text(e.get("type")) for e in events]
        terminal = [kind for kind in kinds if kind in ("turn.completed", "turn.failed")]
        rc = outcome.get("exit_code")
        if type(rc) is not int:
            raise EvidenceUnavailable("Missing invocation outcome")
        state = State.AMBIGUOUS
        if terminal == ["turn.completed"] and kinds[-1] == "turn.completed" and rc == 0:
            state = State.SUCCESS
        elif "turn.failed" in terminal or rc != 0:
            state = State.FAILURE
        after = object_value(outcome.get("worktree_after"))
        head = text(after.get("head"))
        return RegistryObservation(
            observed,
            state,
            rc,
            head,
            after.get("dirty") is False,
            bool(runs) and runs[-1] == binding.invocation,
        )

    def completed(
        self, assignment: VerifiedAssignment, result: ExecutionResult
    ) -> RegistryObservation:
        """Discover session and HEAD from persisted invocation, never agent prose."""
        path = Path(result.log_directory)
        task = assignment.binding.task
        if path.parent != self.root / task or not re.fullmatch(
            r"run-[0-9]{6}", path.name
        ):
            raise EvidenceUnavailable("Invalid completed invocation path")
        budget = ReadBudget(15, time.monotonic)
        provisional = HandoffRequest(
            Binding(
                task,
                assignment.binding.repository,
                assignment.binding.branch,
                assignment.session or "",
                path.name,
            ),
            1,
            assignment.binding.base,
            assignment.binding.base,
        )
        self.verify_assignment(provisional, assignment, budget)
        observed = self.read(provisional, budget)
        if (
            observed.binding.task != task
            or observed.binding.repository != assignment.binding.repository
            or observed.binding.branch != assignment.binding.branch
            or observed.binding.invocation != path.name
            or (
                assignment.session is not None
                and observed.binding.session != assignment.session
            )
            or observed.terminal != State.SUCCESS
            or observed.exit_code != 0
            or not observed.clean
            or not observed.latest
        ):
            raise EvidenceUnavailable("Completed invocation is not eligible")
        return observed
