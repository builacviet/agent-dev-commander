"""Layer: Infrastructure.
Responsibility: Private effect journal, separate observation and short ordered locks.
Dependencies: CI effect contracts, existing dispatch atomic persistence, stdlib.
"""

import fcntl
import hashlib
import json
import os
import re
import stat
import time
from contextlib import ExitStack, contextmanager
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from commander.application.ci_handoff.effects import (
    EffectPlan,
    HandoffEvent,
    HandoffResult,
    Phase,
    Progress,
    ReconciliationRequired,
    Step,
    validate_progress,
)
from commander.application.ci_handoff.evidence import (
    Decision,
    EvidenceUnavailable,
    Outcome,
    State,
)
from commander.application.ci_handoff.policy import validate_request
from commander.application.ci_handoff.post_exit import (
    Observation,
    ObservationPhase,
    PostExitCandidate,
)
from commander.application.dispatch.execution import ExecutionResult
from commander.infrastructure.ci_handoff import ReadBudget, decode_json
from commander.infrastructure.ci_handoff.registry import RegistryReader
from commander.infrastructure.dispatch.execution import atomic, authority_record, now


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _safe(path: Path, *, directory=False):
    if path.resolve(strict=True) != path:
        raise ReconciliationRequired("Unsafe handoff registry path")
    info = path.stat()
    valid_type = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if (
        not valid_type
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
        or (not directory and info.st_nlink != 1)
    ):
        raise ReconciliationRequired("Handoff registry must be private and owned")


def _open(path: Path, *, create=False):
    flags = os.O_RDWR if create else os.O_RDONLY
    if create:
        flags |= os.O_CREAT
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        _safe(path)
        info = os.fstat(fd)
        if (info.st_dev, info.st_ino) != (path.stat().st_dev, path.stat().st_ino):
            raise ReconciliationRequired("Handoff registry record changed")
        return os.fdopen(fd, "r+b" if create else "rb")
    except BaseException:
        os.close(fd)
        raise


class FileEffectJournal:
    def __init__(self, directory: Path):
        self.path = directory / "ci-handoff.json"
        self.plan = None
        self.progress = ()
        self.previous = None

    def load(self, plan: EffectPlan) -> tuple[Progress, ...]:
        if self.plan is not None:
            raise ReconciliationRequired("Journal already bound")
        self.plan = plan
        try:
            with _open(self.path) as stream:
                raw = stream.read(128 * 1024 + 1)
            if len(raw) > 128 * 1024:
                raise ReconciliationRequired("Oversized handoff journal")
            self.previous = raw
            record = decode_json(raw)
            if (
                type(record) is not dict
                or set(record) != {"version", "plan", "progress"}
                or type(record["version"]) is not int
                or record["version"] != 1
                or _canonical(record["plan"]) != _canonical(asdict(plan))
                or type(record["progress"]) is not list
            ):
                raise ReconciliationRequired("Conflicting handoff journal")
            progress = []
            for item in record["progress"]:
                if type(item) is not dict or set(item) != {"step", "phase"}:
                    raise ReconciliationRequired("Malformed handoff journal progress")
                progress.append(Progress(Step(item["step"]), Phase(item["phase"])))
            self.progress = tuple(progress)
            validate_progress(plan, self.progress)
            return self.progress
        except FileNotFoundError:
            # A dangling symlink is not an absent journal.
            if self.path.is_symlink():
                raise ReconciliationRequired("Unsafe handoff journal") from None
            return ()
        except (OSError, ValueError, TypeError, RecursionError):
            raise ReconciliationRequired(
                "Handoff journal unavailable or malformed"
            ) from None
        except EvidenceUnavailable:
            raise ReconciliationRequired(
                "Handoff journal requires reconciliation"
            ) from None

    def record(self, step: Step, phase: Phase) -> None:
        if self.plan is None or type(step) is not Step or type(phase) is not Phase:
            raise ReconciliationRequired("Unbound journal transition")
        for prior in self.progress:
            if prior.step is step and prior.phase is Phase.DONE:
                if phase is Phase.DONE:
                    return
                raise ReconciliationRequired("Cannot reset a completed effect")
        items = list(self.progress)
        if items and items[-1].step is step:
            items[-1] = Progress(step, phase)
        elif phase is Phase.INTENT:
            items.append(Progress(step, phase))
        else:
            raise ReconciliationRequired("Completion without intent")
        candidate = tuple(items)
        validate_progress(self.plan, candidate)
        try:
            _safe(self.path.parent, directory=True)
            if self.path.exists() or self.path.is_symlink():
                _safe(self.path)
            try:
                with _open(self.path) as stream:
                    current = stream.read(128 * 1024 + 1)
            except FileNotFoundError:
                current = None
            if current != self.previous:
                raise ReconciliationRequired("Journal changed during effect scope")
            record = {
                "version": 1,
                "plan": asdict(self.plan),
                "progress": [asdict(item) for item in candidate],
            }
            if len(json.dumps(record, sort_keys=True).encode()) > 128 * 1024:
                raise ReconciliationRequired("Oversized handoff journal")
            atomic(self.path, record)
            _safe(self.path)
            with _open(self.path) as stream:
                self.previous = stream.read(128 * 1024 + 1)
        except OSError:
            raise ReconciliationRequired(
                "Handoff journal persistence unavailable"
            ) from None
        self.progress = candidate


class FileEffectScope:
    """Use the existing registry/task lock names; never create an invocation.

    Each lock scope covers one effect plus bounded eligibility/read-back calls.
    They are released on every error. No polling/sleep or cross-system atomicity.
    """

    def __init__(self, root: Path):
        self.root = root.absolute()

    @contextmanager
    def acquire(self, request):
        validate_request(request)
        if not re.fullmatch(r"run-[0-9]{6}", request.binding.invocation):
            raise ReconciliationRequired("Unsupported registry invocation")
        root = self.root
        task = root / request.binding.task
        run = task / request.binding.invocation
        try:
            for directory in (root, task, run):
                _safe(directory, directory=True)
            with ExitStack() as stack:
                for path in (root / "registry.lock", task / "lock"):
                    lock = stack.enter_context(_open(path, create=True))
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                names = []
                for entry in task.iterdir():
                    if len(names) >= 1000:
                        raise ReconciliationRequired(
                            "Registry inventory limit exceeded"
                        )
                    names.append(entry.name)
                runs = sorted(name for name in names if name.startswith("run-"))
                if (
                    not runs
                    or runs[-1] != run.name
                    or any(not re.fullmatch(r"run-[0-9]{6}", name) for name in runs)
                ):
                    raise ReconciliationRequired("Invocation superseded or malformed")
                yield FileEffectJournal(run)
        except OSError:
            raise ReconciliationRequired("Effect scope unavailable or busy") from None


class FileObservationStore:
    """Bounded sibling observation, separate from the authoritative effect journal.

    Reuse the short registry/task scope for each read/write, never for polling.
    The optimistic comparison rejects another observer's intervening update.
    """

    LIMIT = 16 * 1024

    def __init__(self, root: Path):
        self.root = root.absolute()
        self.scope = FileEffectScope(root)
        self.previous = None
        self.binding = None

    def _binding(self, candidate: PostExitCandidate) -> dict:
        return {
            "request": asdict(candidate.request),
            "assignment_digest": hashlib.sha256(
                _canonical(asdict(candidate.assignment))
            ).hexdigest(),
            "pins": asdict(candidate.pins),
        }

    def _path(self, candidate: PostExitCandidate) -> Path:
        return (
            self.root
            / candidate.request.binding.task
            / candidate.request.binding.invocation
            / "ci-handoff-observation.json"
        )

    def verify_result(
        self, candidate: PostExitCandidate, result: ExecutionResult
    ) -> None:
        validate_request(candidate.request)
        try:
            directory = Path(result.log_directory)
            if (
                not directory.is_absolute()
                or str(directory) != result.log_directory
                or directory != self._path(candidate).parent
            ):
                raise ReconciliationRequired("Completed result invocation mismatch")
            # Also reject symlink aliases/ancestors, non-directories and unsafe
            # ownership/modes, even when the supplied path text matches.
            _safe(directory, directory=True)
        except (OSError, ValueError):
            raise ReconciliationRequired("Completed result path unavailable") from None

    def _verify_invocation(self, candidate: PostExitCandidate) -> None:
        request = candidate.request
        observed = RegistryReader(self.root).read(
            request, ReadBudget(15, time.monotonic)
        )
        if (
            observed.binding != request.binding
            or not observed.latest
            or observed.terminal is not State.SUCCESS
            or observed.exit_code != 0
            or not observed.clean
            or observed.head != request.head
        ):
            raise ReconciliationRequired("Observation invocation is ineligible")
        path = self._path(candidate).parent / "invocation.json"
        with _open(path) as stream:
            raw = stream.read(self.LIMIT + 1)
        if len(raw) > self.LIMIT:
            raise ReconciliationRequired("Oversized invocation binding")
        meta = decode_json(raw)
        if type(meta) is not dict or any(
            meta.get(key) != value
            for key, value in authority_record(candidate.assignment).items()
        ):
            raise ReconciliationRequired("Observation assignment changed")

    def _read(
        self, candidate: PostExitCandidate
    ) -> tuple[bytes | None, Observation | None]:
        path = self._path(candidate)
        try:
            with _open(path) as stream:
                raw = stream.read(self.LIMIT + 1)
        except FileNotFoundError:
            if path.is_symlink():
                raise ReconciliationRequired("Unsafe observation") from None
            return None, None
        if len(raw) > self.LIMIT:
            raise ReconciliationRequired("Oversized observation")
        record = decode_json(raw)
        if (
            type(record) is not dict
            or set(record) != {"version", "binding", "observation", "timestamp"}
            or type(record["version"]) is not int
            or record["version"] != 1
            or _canonical(record["binding"]) != _canonical(self._binding(candidate))
            or type(record["timestamp"]) is not str
        ):
            raise ReconciliationRequired("Malformed or conflicting observation")
        timestamp = datetime.fromisoformat(record["timestamp"])
        if timestamp.utcoffset() is None:
            raise ReconciliationRequired("Invalid observation timestamp")
        return raw, self._decode(record["observation"])

    @staticmethod
    def _decode(record: object) -> Observation:
        def decision(value: object) -> Decision:
            if type(value) is not dict or set(value) != {
                "outcome",
                "reason",
                "run_id",
                "attempt",
                "tested_merge",
            }:
                raise ValueError
            value = Decision(**{**value, "outcome": Outcome(value["outcome"])})
            if (
                type(value.reason) is not str
                or not 1 <= len(value.reason) <= 256
                or any(ord(char) < 32 or ord(char) > 126 for char in value.reason)
                or any(
                    item is not None and (type(item) is not int or item <= 0)
                    for item in (value.run_id, value.attempt)
                )
                or ((value.run_id is None) != (value.attempt is None))
                or (
                    value.tested_merge is not None
                    and (
                        type(value.tested_merge) is not str
                        or not re.fullmatch(r"[0-9a-f]{40}", value.tested_merge)
                    )
                )
            ):
                raise ValueError
            return value

        if type(record) is not dict or set(record) != {"phase", "decision", "handoff"}:
            raise ValueError
        verdict = decision(record["decision"])
        handoff = record["handoff"]
        if handoff is not None:
            if type(handoff) is not dict or set(handoff) != {
                "decision",
                "event",
                "reason",
            }:
                raise ValueError
            handoff = HandoffResult(
                decision(handoff["decision"]),
                HandoffEvent(handoff["event"])
                if handoff["event"] is not None
                else None,
                handoff["reason"],
            )
            if (
                handoff.decision != verdict
                or type(handoff.reason) is not str
                or not 1 <= len(handoff.reason) <= 256
                or any(ord(c) < 32 or ord(c) > 126 for c in handoff.reason)
                or (
                    handoff.event is HandoffEvent.READY_FOR_TL_REVIEW
                    and verdict.outcome is not Outcome.PASS
                )
                or (
                    handoff.event is HandoffEvent.CI_FAILED
                    and verdict.outcome is not Outcome.FAIL
                )
            ):
                raise ValueError
        phase = ObservationPhase(record["phase"])
        if (
            (phase is ObservationPhase.COMPLETE)
            != (handoff is not None and handoff.event is not None)
            or (
                phase is ObservationPhase.EFFECTS
                and (
                    handoff is not None
                    or verdict.outcome not in (Outcome.PASS, Outcome.FAIL)
                )
            )
            or (
                phase is ObservationPhase.POLLING
                and (handoff is not None or verdict.outcome is not Outcome.PENDING)
            )
        ):
            raise ValueError
        return Observation(phase, verdict, handoff)

    def load(self, candidate: PostExitCandidate) -> Observation | None:
        try:
            with self.scope.acquire(candidate.request):
                self._verify_invocation(candidate)
                self.previous, observation = self._read(candidate)
                self.binding = self._binding(candidate)
                return observation
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            raise ReconciliationRequired(
                "Observation unavailable or malformed"
            ) from None

    def save(self, candidate: PostExitCandidate, observation: Observation) -> None:
        try:
            record = {
                "version": 1,
                "binding": self._binding(candidate),
                "observation": asdict(observation),
                "timestamp": now(),
            }
            self._decode(record["observation"])
            if (
                self.binding != record["binding"]
                or len(_canonical(record)) > self.LIMIT
            ):
                raise ReconciliationRequired("Unbound or oversized observation")
            with self.scope.acquire(candidate.request):
                self._verify_invocation(candidate)
                current, _ = self._read(candidate)
                if current != self.previous:
                    raise ReconciliationRequired("Observation changed concurrently")
                path = self._path(candidate)
                atomic(path, record)
                _safe(path)
                self.previous, _ = self._read(candidate)
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            raise ReconciliationRequired(
                "Observation persistence unavailable"
            ) from None
