"""Layer: Infrastructure.
Responsibility: Verify narrow GitHub Ready and deterministic notice effects.
Dependencies: CI effect DTOs, fixed effect transport and stdlib.
"""

import time

from commander.application.ci_handoff.effects import (
    ReadyState,
    ReconciliationRequired,
)
from commander.application.ci_handoff.policy import validate_request
from commander.infrastructure.ci_handoff import integer, object_value, sequence, text
from commander.infrastructure.ci_handoff.transport import Deadline, GitHubEffectClient


class GitHubEffects:
    def __init__(self, client: GitHubEffectClient, *, clock=time.monotonic):
        self.client, self.clock = client, clock

    @property
    def actor(self):
        return self.client.identity.bot_id

    def observe(self, request, *, timeout):
        validate_request(request)
        deadline = Deadline(timeout, self.clock)
        pr = object_value(self.client.pull_request(request.pr, deadline))
        head, base = object_value(pr.get("head")), object_value(pr.get("base"))
        if (
            integer(pr.get("number")) != request.pr
            or object_value(head.get("repo")).get("full_name")
            != request.binding.repository
            or object_value(base.get("repo")).get("full_name")
            != request.binding.repository
            or head.get("sha") != request.head
            or head.get("ref") != request.binding.branch
            or base.get("ref") != "main"
            or pr.get("state") != "open"
            or pr.get("merged") is not False
            or type(pr.get("draft")) is not bool
        ):
            raise ReconciliationRequired("GitHub effect PR association changed")
        return ReadyState(text(pr.get("node_id")), pr["draft"])

    def ready(self, plan, *, timeout):
        result = object_value(
            self.client.ready(plan.node_id, Deadline(timeout, self.clock))
        )
        if result.get("errors"):
            raise ReconciliationRequired("Ready mutation not verified")
        data = object_value(result.get("data"))
        mutation = object_value(data.get("markPullRequestReadyForReview"))
        pr = object_value(mutation.get("pullRequest"))
        if pr.get("id") != plan.node_id or pr.get("isDraft") is not False:
            raise ReconciliationRequired("Ready mutation response mismatch")

    def _notice(self, row, plan, notice):
        row = object_value(row)
        identity = integer(row.get("id"))
        user = object_value(row.get("user"))
        root = f"https://github.com/{plan.request.binding.repository}/pull/{plan.request.pr}"
        if (
            row.get("body") != notice.body
            or integer(user.get("id")) != plan.github_actor
            or plan.github_actor != self.actor
            or user.get("type") != "Bot"
            or row.get("issue_url")
            != f"https://api.github.com/repos/{plan.request.binding.repository}/issues/{plan.request.pr}"
            or row.get("html_url") != f"{root}#issuecomment-{identity}"
        ):
            raise ReconciliationRequired(
                "Conflicting GitHub notice identity/content/target"
            )

    def find_notice(self, plan, notice, *, timeout):
        deadline = Deadline(timeout, self.clock)
        matches, seen = [], set()
        for page in range(1, 11):
            rows = sequence(self.client.comments(plan.request.pr, page, deadline))
            if len(rows) > 100:
                raise ReconciliationRequired("Oversized GitHub comment page")
            for value in rows:
                row = object_value(value)
                identity = integer(row.get("id"))
                if identity in seen or type(row.get("body")) is not str:
                    raise ReconciliationRequired("Ambiguous GitHub comment inventory")
                seen.add(identity)
                if notice.marker in row["body"]:
                    self._notice(row, plan, notice)
                    matches.append(row)
            if len(rows) < 100:
                if len(matches) > 1:
                    raise ReconciliationRequired("Duplicate GitHub notice marker")
                return bool(matches)
        raise ReconciliationRequired("Incomplete GitHub comment inventory")

    def comment(self, plan, notice, *, timeout):
        row = self.client.comment(
            plan.request.pr, notice.body, Deadline(timeout, self.clock)
        )
        self._notice(row, plan, notice)
