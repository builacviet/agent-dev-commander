"""Layer: Infrastructure.
Responsibility: Authenticate operator-bound candidate and versioned Coder receipt.
Dependencies: Existing registry, Notion, GitHub readers and typed application DTOs.

Producer contract (before activation, separately synchronize the Coder skill):
One Coder Conversation comment contains exactly one fenced
```commander-handoff-receipt-v1 JSON object. Fields are exactly the binding
fields in _receipt below, checks (all REQUIRED_CHECKS equal "declared_pass"),
self_review and ac_mapping ("declared_complete"), and limitations (a bounded
list of short strings). No command output, secrets, independent PASS or TL
acceptance. The comment's provider actor/association authenticate authorship,
not command execution. Operator opt-in/pins are the authority, never this text.
Well-formed receipts from earlier invocations of the same task/session may remain in the Conversation;
they never authorize the current invocation or replace its required receipt.
"""

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from commander.application.ci_handoff.evidence import (
    Binding,
    Declaration,
    EvidenceUnavailable,
    HandoffRequest,
    Invocation,
    LocalHandoff,
    Publication,
    PullRequest,
    State,
)
from commander.application.ci_handoff.policy import _typed, validate_request
from commander.application.ci_handoff.post_exit import (
    HandoffPins,
    PostExitCandidate,
    validate_pins,
)
from commander.application.dispatch.execution import ExecutionResult
from commander.application.dispatch.preflight import VerifiedAssignment
from commander.infrastructure.ci_handoff import (
    ReadBudget,
    decode_json,
    integer,
    object_value,
    sequence,
    text,
)
from commander.infrastructure.ci_handoff.github import GitHubEvidenceReader
from commander.infrastructure.ci_handoff.journal import FileObservationStore
from commander.infrastructure.ci_handoff.notion import NotionTaskReader
from commander.infrastructure.ci_handoff.registry import (
    RegistryObservation,
    RegistryReader,
)

REQUIRED_CHECKS = frozenset(
    {
        "ruff_check",
        "ruff_format",
        "pytest",
        "architecture",
        "shell",
        "security_json",
        "diff_check",
    }
)
RECEIPT = "commander-handoff-receipt-v1"


@dataclass(frozen=True)
class InvocationOptIn:
    """Trusted launcher input; same-UID files/modes do not authenticate its issuer."""

    assignment: VerifiedAssignment
    binding: Binding
    head: str
    coder_actor: int
    coder_login: str


def _publication_identity(raw: dict) -> tuple:
    """Compare semantic identity shared by list/detail, excluding provider metadata."""
    actor = object_value(raw.get("user"))

    def branch(key: str) -> tuple[str, str, str]:
        value = object_value(raw.get(key))
        return (
            text(object_value(value.get("repo")).get("full_name")),
            text(value.get("ref")),
            text(value.get("sha")),
        )

    return (
        integer(raw.get("number")),
        text(raw.get("state")),
        (integer(actor.get("id")), text(actor.get("login")), text(actor.get("type"))),
        branch("head"),
        branch("base"),
    )


class AuthorizedHandoffSource:
    def __init__(
        self,
        root: Path,
        pins: HandoffPins,
        opt_in: InvocationOptIn,
        github: GitHubEvidenceReader,
        notion: NotionTaskReader,
        clock: Callable[[], float],
    ):
        validate_pins(pins)
        if not _typed(opt_in, InvocationOptIn):
            raise EvidenceUnavailable("Typed per-invocation opt-in required")
        assigned, binding = opt_in.assignment.binding, opt_in.binding
        request = HandoffRequest(binding, 1, opt_in.head, assigned.base)
        validate_request(request)
        if (
            (binding.task, binding.repository, binding.branch)
            != (assigned.task, assigned.repository, assigned.branch)
            or opt_in.coder_actor != 352479980
            or opt_in.coder_login != "builacviet-wfc-coder[bot]"
            or pins.github_actor in (opt_in.coder_actor, 356641672)
            or assigned.operation not in ("start", "resume")
            or not Path(assigned.worktree).is_absolute()
            or not re.fullmatch(r"[0-9a-f]{64}", assigned.prompt_sha256)
            or (
                assigned.operation == "start"
                and (
                    opt_in.assignment.session is not None
                    or opt_in.assignment.prior_invocation is not None
                )
            )
            or (
                assigned.operation == "resume"
                and (
                    opt_in.assignment.session != binding.session
                    or not re.fullmatch(
                        r"run-[0-9]{6}", opt_in.assignment.prior_invocation or ""
                    )
                    or opt_in.assignment.prior_invocation >= binding.invocation
                )
            )
        ):
            raise EvidenceUnavailable("Conflicting opt-in binding or identities")
        self.root, self.pins, self.opt_in = root, pins, opt_in
        self.github, self.notion, self.clock = github, notion, clock
        self.registry = RegistryReader(root)
        self.receipt: tuple[int, str] | None = None

    def _local(
        self, request: HandoffRequest, budget: ReadBudget
    ) -> RegistryObservation:
        validate_request(request)
        expected = HandoffRequest(
            self.opt_in.binding,
            request.pr,
            self.opt_in.head,
            self.opt_in.assignment.binding.base,
        )
        if request != expected:
            raise EvidenceUnavailable("Opt-in request changed")
        self.registry.verify_assignment(request, self.opt_in.assignment, budget)
        observed = self.registry.read(request, budget)
        if (
            observed.binding != request.binding
            or not observed.latest
            or observed.terminal is not State.SUCCESS
            or observed.exit_code != 0
            or not observed.clean
            or observed.head != request.head
        ):
            raise EvidenceUnavailable(
                "Invocation is not a clean latest successful result"
            )
        return observed

    def _pages(self, resource: str, budget: ReadBudget) -> list[dict]:
        result, ids = [], set()
        separator = "&" if "?" in resource else "?"
        for page in range(1, 11):
            items = sequence(
                decode_json(
                    budget.get(
                        self.github.client,
                        f"{resource}{separator}per_page=100&page={page}",
                    )
                )
            )
            if len(items) > 100:
                raise EvidenceUnavailable("Oversized receipt inventory")
            for item in items:
                item = object_value(item)
                identity = integer(item.get("id"))
                if identity in ids:
                    raise EvidenceUnavailable("Duplicate provider inventory")
                ids.add(identity)
                result.append(item)
            if len(items) < 100:
                return result
        raise EvidenceUnavailable("Incomplete receipt inventory")

    def _publication(self, request: HandoffRequest, budget: ReadBudget) -> PullRequest:
        root = f"/repos/{request.binding.repository}"
        prs = self._pages(
            root
            + f"/pulls?state=open&head=builacviet:{request.binding.branch}&base=main",
            budget,
        )
        if len(prs) != 1:
            raise EvidenceUnavailable("Exactly one assigned open PR required")
        raw = prs[0]
        # Reuse the exact PR/base reader as well as discovery, never trust filtering.
        if raw.get("number") != request.pr:
            raise EvidenceUnavailable("Discovered PR changed")
        exact = budget.json(self.github.client, root + f"/pulls/{request.pr}")
        # List responses omit detail-only fields such as merged; nested repo/user
        # objects can also carry different non-authority metadata.
        if exact.get("merged") is not False:
            raise EvidenceUnavailable("Exact PR detail does not prove unmerged state")
        if _publication_identity(raw) != _publication_identity(exact):
            raise EvidenceUnavailable("Discovery disagrees with exact PR")
        actor = object_value(exact.get("user"))
        if (
            type(actor.get("id")) is not int
            or actor["id"] != self.opt_in.coder_actor
            or actor.get("login") != self.opt_in.coder_login
            or actor.get("type") != "Bot"
        ):
            raise EvidenceUnavailable("Coder publication identity unavailable")
        pr = self.github.pull_request(request, budget)
        if (
            pr.repository != request.binding.repository
            or pr.number != request.pr
            or pr.branch != request.binding.branch
            or pr.head != request.head
            or pr.target != "main"
            or object_value(exact.get("base")).get("sha") != request.base
            or pr.base != request.base
            or not pr.open
        ):
            raise EvidenceUnavailable("Publication changed or is ineligible")
        return pr

    def _receipt(self, request: HandoffRequest, budget: ReadBudget) -> tuple[int, str]:
        root = f"/repos/{request.binding.repository}/issues/{request.pr}"
        matches = []
        expected = {
            **asdict(request.binding),
            "approved_base": request.base,
            "page": self.pins.page,
            "revision": self.pins.revision,
            "pr": request.pr,
            "head": request.head,
            "version": 1,
        }
        for comment in self._pages(root + "/comments", budget):
            body = comment.get("body")
            if type(body) is not str or len(body) > 65536:
                raise EvidenceUnavailable("Malformed handoff comment")
            if RECEIPT not in body:
                continue
            actor = object_value(comment.get("user"))
            if (
                type(actor.get("id")) is not int
                or actor["id"] != self.opt_in.coder_actor
                or actor.get("login") != self.opt_in.coder_login
                or actor.get("type") != "Bot"
                or comment.get("issue_url") != "https://api.github.com" + root
                or body.count(RECEIPT) != 1
            ):
                raise EvidenceUnavailable("Receipt actor or association mismatch")
            blocks = re.findall(
                r"```commander-handoff-receipt-v1\n([^`]{1,8192})\n```", body
            )
            if len(blocks) != 1:
                raise EvidenceUnavailable("Malformed versioned receipt")
            receipt = object_value(decode_json(blocks[0].encode()))
            if (
                set(receipt)
                != set(expected)
                | {"checks", "self_review", "ac_mapping", "limitations"}
                or any(type(receipt.get(k)) is not type(v) for k, v in expected.items())
                or receipt["checks"] != dict.fromkeys(REQUIRED_CHECKS, "declared_pass")
                or receipt["self_review"] != "declared_complete"
                or receipt["ac_mapping"] != "declared_complete"
                or type(receipt["limitations"]) is not list
                or len(receipt["limitations"]) > 16
                or any(
                    type(item) is not str
                    or not 1 <= len(item) <= 512
                    or re.search(r"[\x00-\x1f\x7f]", item)
                    for item in receipt["limitations"]
                )
                or not re.fullmatch(r"run-[0-9]{6}", receipt["invocation"])
                or not re.fullmatch(r"[0-9a-f]{64}", receipt["revision"])
                or any(
                    receipt[k] != expected[k]
                    for k in (
                        "task",
                        "repository",
                        "branch",
                        "session",
                        "page",
                        "pr",
                        "version",
                    )
                )
            ):
                raise EvidenceUnavailable("Incomplete or conflicting declaration")
            # Validate historical bindings too. An older invocation is retained
            # history, not authority for this round; current/future conflicts refuse.
            validate_request(
                HandoffRequest(
                    Binding(
                        receipt["task"],
                        receipt["repository"],
                        receipt["branch"],
                        receipt["session"],
                        receipt["invocation"],
                    ),
                    receipt["pr"],
                    receipt["head"],
                    receipt["approved_base"],
                )
            )
            if receipt["invocation"] < request.binding.invocation:
                continue
            if any(receipt[k] != v for k, v in expected.items()):
                raise EvidenceUnavailable("Receipt does not match current invocation")
            matches.append((comment["id"], body))
        if len(matches) != 1:
            raise EvidenceUnavailable("Exactly one current receipt required")
        if self.receipt is not None and self.receipt != matches[0]:
            raise EvidenceUnavailable("Receipt changed during observation")
        return matches[0]

    def read(
        self, request: HandoffRequest, *, budget: ReadBudget
    ) -> tuple[Invocation, LocalHandoff, Publication]:
        observed = self._local(request, budget)
        if not self.notion.current(request.binding.task, budget):
            raise EvidenceUnavailable("Approved contract changed")
        pr = self._publication(request, budget)
        receipt = self._receipt(request, budget)
        # These final reads occur after the receipt, within the same observation.
        if (
            self._local(request, budget) != observed
            or self._publication(request, budget) != pr
            or not self.notion.current(request.binding.task, budget)
        ):
            raise EvidenceUnavailable("Authority or publication changed")
        self.receipt = receipt
        return (
            Invocation(
                observed.binding,
                observed.binding,
                True,
                observed.terminal,
                observed.exit_code,
            ),
            LocalHandoff(
                observed.binding,
                observed.head,
                True,
                True,
                Declaration.COMPLETE,
                Declaration.COMPLETE,
            ),
            Publication(observed.binding, request.pr, request.head, True),
        )

    def verify(
        self, assignment: VerifiedAssignment, result: ExecutionResult
    ) -> PostExitCandidate:
        if (
            not _typed(assignment, VerifiedAssignment)
            or not _typed(result, ExecutionResult)
            or result.state != "STOPPED_RECONCILE"
            or result.exit_code != 0
            or result.task != self.opt_in.binding.task
            or assignment != self.opt_in.assignment
        ):
            raise EvidenceUnavailable("Assignment differs from operator opt-in")
        budget = ReadBudget(15, self.clock)
        provisional = HandoffRequest(
            self.opt_in.binding, 1, self.opt_in.head, assignment.binding.base
        )
        # Validate local result and authority before any provider access.
        FileObservationStore(self.root).verify_result(
            PostExitCandidate(assignment, provisional, self.pins), result
        )
        self._local(provisional, budget)
        prs = self._pages(
            f"/repos/{self.opt_in.binding.repository}/pulls?state=open&head=builacviet:{self.opt_in.binding.branch}&base=main",
            budget,
        )
        if len(prs) != 1:
            raise EvidenceUnavailable("Exactly one assigned open PR required")
        request = HandoffRequest(
            self.opt_in.binding,
            integer(prs[0].get("number")),
            self.opt_in.head,
            assignment.binding.base,
        )
        self.read(request, budget=budget)
        return PostExitCandidate(assignment, request, self.pins)
