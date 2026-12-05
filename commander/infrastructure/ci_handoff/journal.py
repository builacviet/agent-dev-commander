"""Layer: Infrastructure.
Responsibility: Private per-invocation effect journal and ordered nonblocking locks.
Dependencies: CI effect contracts, existing dispatch atomic persistence, stdlib.
"""

import fcntl
import json
import os
import re
import stat
from contextlib import ExitStack, contextmanager
from dataclasses import asdict
from pathlib import Path

from commander.application.ci_handoff.effects import (
    EffectPlan,
    Phase,
    Progress,
    ReconciliationRequired,
    Step,
    validate_progress,
)
from commander.application.ci_handoff.evidence import EvidenceUnavailable
from commander.application.ci_handoff.policy import validate_request
from commander.infrastructure.ci_handoff import decode_json
from commander.infrastructure.dispatch.execution import atomic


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
