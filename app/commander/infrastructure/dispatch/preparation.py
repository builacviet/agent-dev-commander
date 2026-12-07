"""Layer: Infrastructure.
Responsibility: Resolve bounded GitHub preparation metadata using existing identity transport.
Dependencies: dispatch preparation contracts and existing CI read/transport adapters.
"""

import re
from collections.abc import Callable

from commander.application.ci_handoff.evidence import EvidenceUnavailable
from commander.application.dispatch.preparation import PreparationMetadata
from commander.infrastructure.ci_handoff import (
    ReadBudget,
    ReadResponse,
    integer,
    object_value,
)
from commander.infrastructure.ci_handoff.transport import (
    GITHUB,
    Deadline,
    checked_exchange,
)
from commander.infrastructure.dispatch.assignment_reader import FileAuthorizationReader


class SnapshotAuthorizationReader(FileAuthorizationReader):
    """Reuse prompt hashing; the trusted snapshot replaces a per-task JSON file."""

    def __init__(self, evidence):
        self.evidence = evidence

    def read(self, reference):
        return self.evidence


class PreparationGitHubClient:
    """Only metadata GETs for Commander; no authentication or effects here."""

    def __init__(self, identity, exchange, monotonic: Callable[[], float]):
        if identity.repository != "builacviet/agent-dev-commander":
            raise EvidenceUnavailable("Approved preparation repository required")
        self.identity, self.exchange, self.clock = identity, exchange, monotonic

    def read(self, resource, *, timeout, max_bytes):
        root = "/repos/" + self.identity.repository
        if not re.fullmatch(
            re.escape(root)
            + r"(?:|/actions/workflows/ci\.yml|/contents/\.github/workflows/ci\.yml\?ref=[0-9a-f]{40})",
            resource,
        ):
            raise EvidenceUnavailable("Unapproved preparation resource")
        reply = checked_exchange(
            self.exchange,
            GITHUB + resource,
            headers=self.identity.headers(),
            deadline=Deadline(timeout, self.clock),
            max_bytes=max_bytes,
        )
        return ReadResponse(reply.status, reply.body, reply.complete)


class GitHubPreparationMetadata:
    def __init__(self, client, monotonic: Callable[[], float]):
        self.client, self.clock = client, monotonic

    def resolve(self, assignment):
        binding = assignment.binding
        root = "/repos/" + binding.repository
        budget = ReadBudget(15, self.clock)
        repo = budget.json(self.client, root)
        if repo.get("full_name") != binding.repository:
            raise EvidenceUnavailable("Preparation repository mismatch")
        owner = object_value(repo.get("owner"))
        if owner.get("login") != binding.repository.split("/")[0]:
            raise EvidenceUnavailable("Preparation owner mismatch")
        workflow = budget.json(self.client, root + "/actions/workflows/ci.yml")
        if (
            workflow.get("path") != ".github/workflows/ci.yml"
            or workflow.get("state") != "active"
        ):
            raise EvidenceUnavailable("Preparation workflow mismatch or disabled")
        blob = budget.json(
            self.client, root + "/contents/.github/workflows/ci.yml?ref=" + binding.base
        )
        if (
            blob.get("type") != "file"
            or blob.get("path") != ".github/workflows/ci.yml"
            or type(blob.get("sha")) is not str
            or not re.fullmatch(r"[0-9a-f]{40}", blob["sha"])
        ):
            raise EvidenceUnavailable("Preparation workflow blob unavailable")
        # Contents are resolved at the approved BASE, never at a mutable branch.
        return PreparationMetadata(
            integer(owner.get("id")),
            integer(repo.get("id")),
            integer(workflow.get("id")),
            blob["sha"],
        )
