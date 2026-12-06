"""Layer: Infrastructure.
Responsibility: Verify pinned Notion contract, Status-only effect and routing notice.
Dependencies: CI effect contracts, existing Notion task reader, fixed transport, stdlib.
"""

import re
import time

from commander.application.ci_handoff.effects import ReconciliationRequired, TaskState
from commander.application.ci_handoff.policy import validate_request
from commander.infrastructure.ci_handoff import ReadBudget, object_value, sequence, text
from commander.infrastructure.ci_handoff.notion import NotionTaskReader
from commander.infrastructure.ci_handoff.transport import Deadline, NotionEffectClient


class NotionEffects:
    def __init__(
        self,
        client: NotionEffectClient,
        contract_client,
        *,
        revision_heading: str,
        approved_digest: str,
        status_property: str,
        clock=time.monotonic,
    ):
        self.client, self.clock = client, clock
        self.property = text(status_property)
        self.reader = NotionTaskReader(
            contract_client,
            client.page,
            revision_heading=revision_heading,
            approved_digest=approved_digest,
            # Broader observation is needed for recovery, never general eligibility.
            # CompleteHandoff permits a target Status only with exact journal intent.
            eligible_statuses=frozenset({"In Progress", "Review", "Blocked"}),
        )

    @property
    def actor(self):
        return self.client.identity.bot_id

    def _status(self, raw):
        page = object_value(raw)
        properties = object_value(page.get("properties"))
        status = object_value(properties.get("Status"))
        if (
            page.get("id") != self.client.page
            or page.get("archived") is not False
            or page.get("in_trash") is not False
            or status.get("id") != self.property
            or status.get("type") != "status"
        ):
            raise ReconciliationRequired("Notion Status property/target changed")
        return text(object_value(status.get("status")).get("name"))

    def observe(self, request, *, timeout):
        validate_request(request)
        deadline = Deadline(timeout, self.clock)
        if not self.reader.current(
            request.binding.task, ReadBudget(deadline.remaining(), self.clock)
        ):
            raise ReconciliationRequired("Notion task contract no longer eligible")
        page = object_value(self.client.page_state(deadline))
        properties = object_value(page.get("properties"))
        gate = object_value(object_value(properties.get("Owner Gate")).get("select"))
        task = object_value(properties.get("Task ID"))
        task_id = "".join(
            text(object_value(item).get("plain_text"))
            for item in sequence(task.get("rich_text"))
        )
        if gate.get("name") != "Approved" or task_id != request.binding.task:
            raise ReconciliationRequired("Notion task authority changed")
        return TaskState(
            self.client.page, self.reader.digest, self.property, self._status(page)
        )

    def set_status(self, plan, *, timeout):
        self._target(plan)
        raw = self.client.status(
            plan.status_property, plan.status, Deadline(timeout, self.clock)
        )
        if self._status(raw) != plan.status:
            raise ReconciliationRequired("Notion Status response mismatch")

    def _target(self, plan):
        if (
            plan.page != self.client.page
            or plan.status_property != self.property
            or plan.revision != self.reader.digest
            or plan.notion_actor != self.actor
        ):
            raise ReconciliationRequired("Notion effect target mismatch")

    def _body(self, row):
        parts = []
        for raw in sequence(row.get("rich_text")):
            item = object_value(raw)
            content = text(item.get("plain_text"))
            if item.get("type") != "text":
                raise ReconciliationRequired("Unsupported Notion comment text")
            if "text" in item and object_value(item["text"]).get("content") != content:
                raise ReconciliationRequired("Conflicting Notion comment text")
            parts.append(content)
        return "".join(parts)

    def _notice(self, row, plan, notice):
        self._target(plan)
        row = object_value(row)
        if not re.fullmatch(
            r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", text(row.get("id"))
        ):
            raise ReconciliationRequired("Malformed Notion comment identity")
        if (
            object_value(row.get("created_by")).get("id") != plan.notion_actor
            or object_value(row.get("parent")).get("page_id") != plan.page
            or self._body(row) != notice.body
        ):
            raise ReconciliationRequired(
                "Conflicting Notion notice identity/content/target"
            )

    def find_notice(self, plan, notice, *, timeout):
        self._target(plan)
        deadline = Deadline(timeout, self.clock)
        cursor, cursors, seen, matches = None, set(), set(), []
        for _ in range(10):
            page = object_value(self.client.comments(cursor, deadline))
            rows = sequence(page.get("results"))
            if len(rows) > 100:
                raise ReconciliationRequired("Oversized Notion comment page")
            for raw in rows:
                row = object_value(raw)
                identity = text(row.get("id"))
                if identity in seen:
                    raise ReconciliationRequired("Repeated Notion comment identity")
                seen.add(identity)
                if notice.marker in self._body(row):
                    self._notice(row, plan, notice)
                    matches.append(row)
            if page.get("has_more") is False and page.get("next_cursor") is None:
                if len(matches) > 1:
                    raise ReconciliationRequired("Duplicate Notion notice marker")
                return bool(matches)
            if page.get("has_more") is not True or not rows:
                raise ReconciliationRequired("Incomplete Notion comment inventory")
            cursor = text(page.get("next_cursor"))
            if cursor in cursors:
                raise ReconciliationRequired("Repeated Notion comment cursor")
            cursors.add(cursor)
        raise ReconciliationRequired("Incomplete Notion comment inventory")

    def comment(self, plan, notice, *, timeout):
        self._target(plan)
        row = self.client.comment(notice.body, Deadline(timeout, self.clock))
        self._notice(row, plan, notice)
