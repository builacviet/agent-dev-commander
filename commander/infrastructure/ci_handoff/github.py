"""Layer: Infrastructure.
Responsibility: Translate bounded GitHub PR/run/job/checkout evidence, never policy.
Dependencies: CI DTOs, feature-local read client, Python standard library.
"""

import re
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlencode

from commander.application.ci_handoff.evidence import (
    EvidenceUnavailable,
    HandoffRequest,
    Job,
    PullRequest,
    Run,
    State,
)
from commander.infrastructure.ci_handoff import (
    IReadClient,
    ReadBudget,
    integer,
    object_value,
    sequence,
    text,
)

WORKFLOW = ".github/workflows/ci.yml"
JOBS = {"Commander checks": "checks", "Commander image smoke": "image-smoke"}


@dataclass(frozen=True)
class JobStep:
    number: int
    name: str
    state: State


@dataclass(frozen=True)
class CompletedJobEvidence:
    """Already bounded, complete log and metadata from one required job read."""

    id: int
    run_id: int
    attempt: int
    name: str
    steps: tuple[JobStep, ...]
    log: bytes


@dataclass(frozen=True)
class WorkflowTrust:
    workflow_id: int
    blob_sha: str


@dataclass(frozen=True)
class RunEventProof:
    """Exact event provenance from the injected source, never REST inference.

    The source must establish the association and exact action for this attempt
    from trusted evidence. PR body, agent prose and REST event alone are invalid.
    """

    run_id: int
    attempt: int
    repository: str
    pr: int
    head: str
    base: str
    event: str
    action: str


class IRunEventSource(Protocol):
    def read(
        self,
        request: HandoffRequest,
        run_id: int,
        attempt: int,
        jobs: tuple[CompletedJobEvidence, ...],
        *,
        timeout: float,
    ) -> RunEventProof | None:
        """Parse already-read evidence or return None; never fetch provider data."""
        ...


def _sha(value: object) -> str:
    if type(value) is not str or not re.fullmatch(r"[0-9a-f]{40}", value):
        raise EvidenceUnavailable("Invalid GitHub commit identity")
    return value


def _state(raw: dict) -> State:
    status, conclusion = raw.get("status"), raw.get("conclusion")
    if (
        status in ("queued", "in_progress", "waiting", "pending", "requested")
        and conclusion is None
    ):
        return State.PENDING
    if status != "completed":
        return State.AMBIGUOUS
    return {
        "success": State.SUCCESS,
        "failure": State.FAILURE,
        "timed_out": State.FAILURE,
        "cancelled": State.CANCELLED,
    }.get(conclusion, State.AMBIGUOUS)


def _lines(log: bytes) -> list[str]:
    try:
        return [
            re.sub(r"^\d{4}-\d\d-\d\dT\S+\s+", "", line)
            for line in log.decode("utf-8").splitlines()
        ]
    except UnicodeError:
        raise EvidenceUnavailable("Malformed job log") from None


def checkout(log: bytes, pr: int) -> tuple[str | None, str | None]:
    """Accept one actual checkout/log/Tested SHA sequence, with optional timestamps.

    Conflicting/repeated markers and truncated sequences cannot establish proof.
    The caller obtains a complete bounded log from the exact job endpoint.
    """
    lines = _lines(log)
    checkouts = [
        line
        for line in lines
        if line.startswith("[command]") and "git checkout " in line
    ]
    commands = [
        i
        for i, line in enumerate(lines)
        if line == "[command]/usr/bin/git log -1 --format=%H"
    ]
    tested = [
        line.removeprefix("Tested SHA: ")
        for line in lines
        if line.startswith("Tested SHA:")
    ]
    expected = f"[command]/usr/bin/git checkout --progress --force refs/remotes/pull/{pr}/merge"
    if (
        len(checkouts) != 1
        or checkouts[0] != expected
        or len(commands) != 1
        or len(tested) != 1
    ):
        return None, None
    index = commands[0]
    if index + 1 >= len(lines) or lines.index(expected) >= index:
        return None, None
    if (
        next(i for i, line in enumerate(lines) if line.startswith("Tested SHA:"))
        <= index + 1
    ):
        return None, None
    sha = lines[index + 1]
    if not re.fullmatch(r"[0-9a-f]{40}", sha) or tested != [sha]:
        return None, None
    return sha, f"refs/pull/{pr}/merge"


class JobLogEventSource:
    """Parse the pinned workflow's output before any candidate execution.

    Only reader-supplied complete required job logs are accepted. Shell source
    echoes (including ANSI-prefixed source) cannot match an output marker.
    """

    def read(
        self,
        request: HandoffRequest,
        run_id: int,
        attempt: int,
        jobs: tuple[CompletedJobEvidence, ...],
        *,
        timeout: float,
    ) -> RunEventProof | None:
        proofs = []
        for job in jobs:
            if (
                job.run_id != run_id
                or job.attempt != attempt
                or job.name not in JOBS
                or job.id <= 0
            ):
                raise EvidenceUnavailable("Wrong provenance job identity")
            steps = job.steps
            if (
                len({step.number for step in steps}) != len(steps)
                or tuple(step.number for step in steps)
                != tuple(sorted(step.number for step in steps))
                or [(step.number, step.name, step.state) for step in steps[:3]]
                != [
                    (1, "Set up job", State.SUCCESS),
                    (2, "Run actions/checkout@v6", State.SUCCESS),
                    (3, "Record CI provenance", State.SUCCESS),
                ]
                or sum(step.name == "Record CI provenance" for step in steps) != 1
            ):
                raise EvidenceUnavailable("CI provenance step not proven")
            lines = _lines(job.log)
            markers = [
                i for i, line in enumerate(lines) if line.startswith("CI_PROVENANCE_")
            ]
            if len(markers) != 1:
                raise EvidenceUnavailable("Missing or repeated CI provenance")
            index = markers[0]
            match = re.fullmatch(
                r"CI_PROVENANCE_V1 ([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+) ([1-9][0-9]*) ([1-9][0-9]*) ([1-9][0-9]*) ([0-9a-f]{40}) ([0-9a-f]{40}) (pull_request) (opened|reopened|synchronize)",
                lines[index],
            )
            if match is None:
                raise EvidenceUnavailable("Malformed CI provenance")
            repository, identity, number, pr, head, base, event, action = match.groups()
            proof = RunEventProof(
                int(identity),
                int(number),
                repository,
                int(pr),
                head,
                base,
                event,
                action,
            )
            if (
                proof.run_id,
                proof.attempt,
                proof.repository,
                proof.pr,
                proof.head,
                proof.base,
            ) != (
                run_id,
                attempt,
                request.binding.repository,
                request.pr,
                request.head,
                request.base,
            ):
                raise EvidenceUnavailable("Conflicting CI provenance")
            sha, _ = checkout(job.log, proof.pr)
            command = (
                lines.index("[command]/usr/bin/git log -1 --format=%H") if sha else -1
            )
            if (
                sha is None
                or index <= command + 1
                or index + 1 >= len(lines)
                or lines[index + 1] != f"Tested SHA: {sha}"
            ):
                raise EvidenceUnavailable("CI provenance checkout sequence not proven")
            proofs.append(proof)
        if proofs and any(proof != proofs[0] for proof in proofs):
            raise EvidenceUnavailable("Required jobs disagree on CI provenance")
        return proofs[0] if proofs else None


class GitHubEvidenceReader:
    def __init__(
        self, client: IReadClient, trust: WorkflowTrust, events: IRunEventSource
    ):
        integer(trust.workflow_id)
        _sha(trust.blob_sha)
        self.client, self.trust, self.events = client, trust, events

    def _pages(
        self, resource: str, key: str, budget: ReadBudget, query=None
    ) -> tuple[dict, ...]:
        result, total = [], None
        for number in range(1, 11):
            params = {**(query or {}), "per_page": 100, "page": number}
            page = budget.json(self.client, resource + "?" + urlencode(params))
            count = page.get("total_count")
            if (
                type(count) is not int
                or not 0 <= count <= 1000
                or (total is not None and count != total)
            ):
                raise EvidenceUnavailable("Incomplete GitHub pagination")
            total = count
            items = sequence(page.get(key))
            if len(items) > 100 or len(result) + len(items) > total:
                raise EvidenceUnavailable("Conflicting GitHub inventory")
            result.extend(object_value(item) for item in items)
            if len(result) == total:
                ids = [integer(item.get("id")) for item in result]
                if len(set(ids)) != len(ids):
                    raise EvidenceUnavailable("Repeated GitHub inventory identity")
                return tuple(result)
            if len(items) != 100:
                raise EvidenceUnavailable("Truncated GitHub inventory")
        raise EvidenceUnavailable("GitHub pagination limit exceeded")

    def pull_request(self, request: HandoffRequest, budget: ReadBudget) -> PullRequest:
        root = f"/repos/{request.binding.repository}"
        raw = budget.json(self.client, f"{root}/pulls/{request.pr}")
        base, head = object_value(raw.get("base")), object_value(raw.get("head"))
        repo = text(object_value(base.get("repo")).get("full_name"))
        # Fork identity cannot be inferred from an equal branch name.
        if object_value(head.get("repo")).get("full_name") != repo:
            raise EvidenceUnavailable("Unsupported PR source repository")
        main = budget.json(self.client, root + "/git/ref/heads/main")
        if main.get("ref") != "refs/heads/main":
            raise EvidenceUnavailable("Wrong target reference")
        return PullRequest(
            repo,
            integer(raw.get("number")),
            text(head.get("ref")),
            _sha(head.get("sha")),
            text(base.get("ref")),
            _sha(object_value(main.get("object")).get("sha")),
            raw.get("state") == "open" and raw.get("merged") is False,
        )

    def _inventory(
        self, request: HandoffRequest, budget: ReadBudget
    ) -> tuple[dict, ...]:
        return self._pages(
            f"/repos/{request.binding.repository}/actions/workflows/{self.trust.workflow_id}/runs",
            "workflow_runs",
            budget,
            {"event": "pull_request", "head_sha": request.head},
        )

    def runs(self, request: HandoffRequest, budget: ReadBudget) -> tuple[Run, ...]:
        root = f"/repos/{request.binding.repository}"
        workflow = budget.json(
            self.client, f"{root}/actions/workflows/{self.trust.workflow_id}"
        )

        def pinned(sha: str) -> bool:
            content = budget.json(self.client, f"{root}/contents/{WORKFLOW}?ref={sha}")
            return (
                content.get("path") == WORKFLOW
                and content.get("sha") == self.trust.blob_sha
                and content.get("type") == "file"
            )

        # Read each immutable revision once, even if multiple runs share it.
        pins = {sha: pinned(sha) for sha in (request.base, request.head)}
        trusted = (
            workflow.get("id") == self.trust.workflow_id
            and workflow.get("path") == WORKFLOW
            and workflow.get("state") == "active"
            and all(pins.values())
        )
        inventory = self._inventory(request, budget)
        if not inventory and not trusted:
            # No Run exists to carry this known conflict to application policy.
            raise EvidenceUnavailable("Untrusted workflow with no run evidence")
        runs = []
        for raw in inventory:
            identity, number, attempt = (
                integer(raw.get(key)) for key in ("id", "run_number", "run_attempt")
            )
            repository = text(object_value(raw.get("repository")).get("full_name"))
            if (
                repository != request.binding.repository
                or raw.get("workflow_id") != self.trust.workflow_id
                or raw.get("path") != WORKFLOW
                or raw.get("event") != "pull_request"
                or raw.get("head_sha") != request.head
                or raw.get("head_branch") != request.binding.branch
            ):
                raise EvidenceUnavailable("Conflicting workflow inventory provenance")
            associations = sequence(raw.get("pull_requests"))
            if len(associations) > 1:
                raise EvidenceUnavailable("Ambiguous run PR association")
            for association in associations:
                association = object_value(association)
                if (
                    association.get("number") != request.pr
                    or object_value(association.get("head")).get("sha") != request.head
                    or object_value(association.get("base")).get("sha") != request.base
                ):
                    raise EvidenceUnavailable("Conflicting run PR association")
            jobs = []
            completed = []
            tested = set()
            for job in self._pages(
                f"{root}/actions/runs/{identity}/attempts/{attempt}/jobs",
                "jobs",
                budget,
            ):
                name = text(job.get("name"))
                if (
                    integer(job.get("run_id")) != identity
                    or integer(job.get("run_attempt")) != attempt
                ):
                    raise EvidenceUnavailable("Wrong job run or attempt")
                if name not in JOBS:
                    continue
                state = _state(job)
                sha, ref = None, None
                if state is not State.PENDING:
                    log = budget.get(
                        self.client,
                        f"{root}/actions/jobs/{integer(job.get('id'))}/logs",
                    )
                    completed.append(
                        CompletedJobEvidence(
                            integer(job.get("id")),
                            identity,
                            attempt,
                            name,
                            tuple(
                                JobStep(
                                    integer(step.get("number")),
                                    text(step.get("name")),
                                    _state(step),
                                )
                                for step in (
                                    object_value(item)
                                    for item in sequence(job.get("steps", []))
                                )
                            ),
                            log,
                        )
                    )
                    sha, ref = checkout(log, request.pr)
                    if sha is not None:
                        tested.add(sha)
                jobs.append(Job(identity, attempt, JOBS[name], name, state, sha, ref))
            proof = self.events.read(
                request, identity, attempt, tuple(completed), timeout=budget.remaining()
            )
            budget.remaining()
            if proof is not None and type(proof) is not RunEventProof:
                raise EvidenceUnavailable("Malformed run event proof")
            if proof is not None and (
                integer(proof.run_id) != identity or integer(proof.attempt) != attempt
            ):
                raise EvidenceUnavailable("Wrong event proof attempt")
            merge = next(iter(tested)) if len(tested) == 1 else None
            parents = ()
            if merge is not None:
                commit = budget.json(self.client, f"{root}/git/commits/{merge}")
                if commit.get("sha") != merge:
                    raise EvidenceUnavailable("Wrong tested commit")
                parents = tuple(
                    _sha(object_value(p).get("sha"))
                    for p in sequence(commit.get("parents"))
                )
                if merge not in pins:
                    pins[merge] = pinned(merge)
            runs.append(
                Run(
                    identity,
                    number,
                    attempt,
                    proof.repository if proof else repository,
                    proof.pr if proof else 0,
                    proof.head if proof else raw["head_sha"],
                    proof.base if proof else "",
                    WORKFLOW,
                    proof.event if proof else raw["event"],
                    proof.action if proof else "",
                    trusted and (merge is None or pins[merge]),
                    _state(raw),
                    merge,
                    parents,
                    tuple(jobs),
                )
            )
        # Detect a rerun/new run/status change while pages and job logs were read.
        if self._inventory(request, budget) != inventory:
            raise EvidenceUnavailable("Workflow inventory changed during observation")
        return tuple(runs)
