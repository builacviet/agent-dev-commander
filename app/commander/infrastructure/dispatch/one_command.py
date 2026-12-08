"""Layer: Infrastructure.
Responsibility: Exclusive Git/artifact preparation and bounded legacy launcher startup.
Dependencies: dispatch application contracts, Git reader and standard library.
"""

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from string import Template

from commander.application.dispatch.evidence import ReadRefusal
from commander.application.dispatch.one_command import MaterializedStart, StartupSummary
from commander.application.dispatch.preflight import StartAssignment
from commander.application.dispatch.preparation import (
    ApprovalSnapshot,
    ApprovedIntent,
    PreparationSettings,
    RuntimeArtifacts,
)
from commander.infrastructure.ci_handoff import object_value
from commander.infrastructure.dispatch.assignment_reader import _git

TEMPLATE_PATH = "templates/dispatch/start-v1.txt"


def private_json(reference: str) -> dict:
    """Explicit operator-owned input is trusted only under the existing same-UID model."""
    path = Path(reference).absolute()
    if path.resolve(strict=True) != path:
        raise ReadRefusal("Private operator input required")
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise ReadRefusal("Private operator input required")
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ReadRefusal("Operator input too large")
    value = json.loads(raw)
    if type(value) is not dict:
        raise ReadRefusal("Operator input object required")
    return value


@dataclass(frozen=True)
class OperatorInputs:
    snapshot: ApprovalSnapshot
    settings: PreparationSettings
    account_id: int
    repository_id: int


def read_operator_inputs(snapshot_path: str, settings_path: str) -> OperatorInputs:
    """Decode operator-owned transport data without authenticating or creating approval."""
    raw = private_json(snapshot_path)
    raw["approved_intent"] = ApprovedIntent(**object_value(raw["approved_intent"]))
    blocks = raw.get("approved_blocks", [])
    if type(blocks) is not list or any(type(v) is not str for v in blocks):
        raise ReadRefusal("Invalid approved blocks")
    raw["approved_blocks"] = frozenset(blocks)
    snapshot = ApprovalSnapshot(**raw)
    config = private_json(settings_path)
    if set(config) != {"preparation", "github_identity"}:
        raise ReadRefusal("Invalid shared settings")
    values = dict(object_value(config["preparation"]))
    hosts = values.get("trusted_log_hosts", [])
    if type(hosts) is not list or any(type(v) is not str for v in hosts):
        raise ReadRefusal("Invalid trusted log hosts")
    values["trusted_log_hosts"] = frozenset(hosts)
    settings = PreparationSettings(**values)
    identity = object_value(config["github_identity"])
    if set(identity) != {"account_id", "repository_id"} or any(
        type(v) is not int or v <= 0 for v in identity.values()
    ):
        raise ReadRefusal("Invalid shared identity pins")
    return OperatorInputs(
        snapshot, settings, identity["account_id"], identity["repository_id"]
    )


def private_write(path: Path, value: str):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(value)
        stream.flush()
        os.fsync(stream.fileno())


class GitStartWorkspace:
    def __init__(self, checkout: Path, worktree: Path, artifacts: Path):
        self.checkout, self.worktree, self.artifacts = checkout, worktree, artifacts

    def create(self, snapshot):
        intent = snapshot.approved_intent
        if not re.fullmatch(r"[0-9a-f]{40}", intent.base) or not re.fullmatch(
            r"codex/[A-Za-z0-9._/-]+", intent.branch
        ):
            raise ReadRefusal("Invalid approved Git binding")
        checkout = self.checkout.resolve(strict=True)
        worktree, artifacts = self.worktree.absolute(), self.artifacts.absolute()
        if (
            worktree.parent.resolve(strict=True) != worktree.parent
            or artifacts.parent.resolve(strict=True) != artifacts.parent
            or os.path.lexists(worktree)
            or os.path.lexists(artifacts)
        ):
            raise ReadRefusal("Fresh worktree and artifact destinations required")
        if (
            artifacts == worktree
            or worktree in artifacts.parents
            or artifacts in worktree.parents
            or artifacts == checkout
            or checkout in artifacts.parents
        ):
            raise ReadRefusal("Artifacts must be outside worktrees")
        if _git(str(checkout), "remote", "get-url", "origin") not in (
            f"https://github.com/{intent.repository}.git",
            f"https://github.com/{intent.repository}",
            f"git@github.com:{intent.repository}.git",
        ):
            raise ReadRefusal("Repository mismatch")
        if (
            _git(str(checkout), "rev-parse", "--verify", intent.base + "^{commit}")
            != intent.base
        ):
            raise ReadRefusal("Exact approved BASE required")
        _git(str(checkout), "check-ref-format", "--branch", intent.branch)
        # Read the blob from the exact approved commit, never from either checkout.
        template = _git(str(checkout), "show", intent.base + ":" + TEMPLATE_PATH)
        prompt = (
            Template(template).substitute(
                page=snapshot.page,
                contract=json.dumps(
                    asdict(snapshot),
                    sort_keys=True,
                    separators=(",", ":"),
                    default=lambda v: sorted(v),
                ),
            )
            + "\n"
        )
        if not prompt.strip() or prompt.startswith("-") or "\x00" in prompt:
            raise ReadRefusal("Invalid versioned prompt")
        # No --force, checkout/reset, adoption, deletion or cleanup on failure.
        # Git atomically refuses an existing branch or registered destination.
        _git(
            str(checkout),
            "worktree",
            "add",
            "-b",
            intent.branch,
            str(worktree),
            intent.base,
        )
        if artifacts == worktree or worktree in artifacts.parents:
            raise ReadRefusal("Artifacts must be outside worktree")
        artifacts.mkdir(mode=0o700)
        private_write(artifacts / "prompt.txt", prompt)
        runtime = RuntimeArtifacts(
            str(worktree), hashlib.sha256(prompt.encode()).hexdigest()
        )
        request = StartAssignment(
            intent.task,
            intent.repository,
            intent.base,
            intent.branch,
            str(worktree),
            intent.model,
            intent.effort,
            intent.network,
            str(artifacts / "prompt.txt"),
            str(artifacts / "authorization.json"),
        )
        return MaterializedStart(request, runtime, str(artifacts / "manifest.json"))


class LegacyStartupLauncher:
    def __init__(
        self,
        entrypoint: Path,
        root: Path,
        *,
        spawn=subprocess.Popen,
        clock=time.monotonic,
        sleep=time.sleep,
        observe=None,
    ):
        self.entrypoint, self.root = entrypoint, root
        self.spawn, self.clock, self.sleep = spawn, clock, sleep
        self.observe = observe or self._observe

    def _observe(self, assignment):
        # Reuse inherited-lock and process-starttime evidence from the existing reader.
        from commander.infrastructure.dispatch.invocation_reader import (
            FileInvocationReader,
        )

        reader = FileInvocationReader(self.root)
        if not (self.root / assignment.binding.task).exists():
            return None
        evidence = reader.read_task(assignment.binding.task)
        if not evidence.invocations:
            return None
        latest = evidence.invocations[-1]
        metadata = reader.legacy_records[latest.invocation]["metadata"]
        if any(metadata.get(k) != v for k, v in asdict(assignment.binding).items()):
            raise ReadRefusal("Startup registry binding mismatch")
        return StartupSummary(
            assignment.binding.task,
            "running" if latest.live and not latest.has_outcome else "starting",
            latest.invocation,
        )

    def start(self, materialized, assignment):
        request = materialized.request
        # The authority file is generated from the verified independent snapshot;
        # a caller never supplies arbitrary prompt/authorization CLI fields.
        private_write(
            Path(request.authorization),
            json.dumps(
                {**asdict(assignment.binding), "approved": True}, sort_keys=True
            ),
        )
        command = [sys.executable, str(self.entrypoint), "start"]
        for name, value in asdict(request).items():
            command.extend(["--" + name, value])
        command.extend(["--automation-authorization", materialized.manifest])
        directory = Path(materialized.manifest).parent
        # stdout/stderr are private and never copied into startup JSON.
        with open(
            directory / "launcher.log", "xb", opener=lambda p, f: os.open(p, f, 0o600)
        ) as log:
            process = self.spawn(
                command,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                start_new_session=True,
            )
        deadline = self.clock() + 1.0
        last = None
        while True:
            if process.poll() is not None:
                return StartupSummary(
                    request.task,
                    "stopped",
                    last.invocation if last else None,
                    "Launcher exited; reconcile private registry and logs",
                )
            try:
                last = self.observe(assignment)
            except FileNotFoundError:
                last = None
            if last is not None and last.status == "running":
                return last
            if self.clock() >= deadline:
                return StartupSummary(
                    request.task, "starting", last.invocation if last else None
                )
            self.sleep(0.05)
