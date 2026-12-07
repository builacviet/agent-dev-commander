"""Layer: Infrastructure.
Responsibility: Read complete pinned Notion contract and current task eligibility.
Dependencies: CI bounded read client and standard library; no Notion writes.
"""

import hashlib
import json
import re
from urllib.parse import urlencode

from commander.application.ci_handoff.evidence import EvidenceUnavailable
from commander.infrastructure.ci_handoff import (
    IReadClient,
    ReadBudget,
    object_value,
    sequence,
    text,
)


def _current_contract(blocks: list[dict], depth: int = 0) -> list[dict]:
    """Project contract blocks while excluding references to separate pages."""
    if depth > 4:
        raise EvidenceUnavailable("Contract nesting limit exceeded")
    result = []
    for value in sequence(blocks):
        block = object_value(value).copy()
        if text(block.get("type")) == "child_page":
            continue
        if "children" in block:
            block["children"] = _current_contract(block["children"], depth + 1)
        result.append(block)
    return result


def contract_digest(blocks: list[dict]) -> str:
    """Pin the current contract using the same projection for creation and reads.

    Later integration must obtain this pin from the approved contract, never
    compute an expected pin from an unverified current response. Separate
    child_page references (including their metadata and any preloaded contents)
    are excluded: Decision History is not current authority. Ordinary nested
    contract blocks remain included, with complete pagination required.
    """
    return hashlib.sha256(
        json.dumps(
            _current_contract(blocks),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode()
    ).hexdigest()


class NotionTaskReader:
    def __init__(
        self,
        client: IReadClient,
        page: str,
        *,
        revision_heading: str,
        approved_digest: str,
        eligible_statuses: frozenset[str],
    ):
        if (
            type(page) is not str
            or not re.fullmatch(
                r"[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", page
            )
            or type(approved_digest) is not str
            or not re.fullmatch(r"[0-9a-f]{64}", approved_digest)
            or type(revision_heading) is not str
            or not 1 <= len(revision_heading) <= 4096
            or type(eligible_statuses) is not frozenset
            or not eligible_statuses
            or any(type(value) is not str or not value for value in eligible_statuses)
        ):
            raise ValueError("Invalid pinned task contract")
        self.client, self.page = client, page
        self.heading, self.digest = revision_heading, approved_digest
        self.statuses = eligible_statuses

    def _blocks(
        self, parent: str, budget: ReadBudget, seen: set, depth=0
    ) -> list[dict]:
        if depth > 4:
            raise EvidenceUnavailable("Contract nesting limit exceeded")
        result, cursors = [], set()
        cursor = None
        for _ in range(10):
            query = {"page_size": 100}
            if cursor is not None:
                query["start_cursor"] = cursor
            page = budget.json(
                self.client, f"/v1/blocks/{parent}/children?{urlencode(query)}"
            )
            items = sequence(page.get("results"))
            if len(items) > 100:
                raise EvidenceUnavailable("Contract page limit exceeded")
            for value in items:
                block = object_value(value).copy()
                identity = text(block.get("id"))
                if (
                    not re.fullmatch(
                        r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", identity
                    )
                    or identity in seen
                ):
                    raise EvidenceUnavailable("Ambiguous contract block identity")
                seen.add(identity)
                if len(seen) > 500 or type(block.get("has_children")) is not bool:
                    raise EvidenceUnavailable("Incomplete or oversized contract")
                kind = text(block.get("type"))
                if block["has_children"] and kind != "child_page":
                    block["children"] = self._blocks(identity, budget, seen, depth + 1)
                result.append(block)
            if page.get("has_more") is False and page.get("next_cursor") is None:
                return result
            if page.get("has_more") is not True or not items:
                raise EvidenceUnavailable("Incomplete contract pagination")
            cursor = text(page.get("next_cursor"))
            if cursor in cursors:
                raise EvidenceUnavailable("Repeated contract cursor")
            cursors.add(cursor)
        raise EvidenceUnavailable("Contract pagination limit exceeded")

    def current(self, task: str, budget: ReadBudget) -> bool:
        page = budget.json(self.client, f"/v1/pages/{self.page}")
        if text(page.get("id")).replace("-", "") != self.page.replace("-", ""):
            raise EvidenceUnavailable("Wrong task page")
        properties = object_value(page.get("properties"))
        task_id = object_value(properties.get("Task ID"))
        rich = sequence(task_id.get("rich_text"))
        actual_task = "".join(
            text(object_value(item).get("plain_text")) for item in rich
        )
        gate = object_value(object_value(properties.get("Owner Gate")).get("select"))
        status = object_value(object_value(properties.get("Status")).get("status"))
        blocks = self._blocks(self.page, budget, set())
        headings = []
        for block in blocks:
            if block["type"] in ("heading_1", "heading_2", "heading_3"):
                payload = object_value(block.get(block["type"]))
                headings.append(
                    "".join(
                        text(object_value(item).get("plain_text"))
                        for item in sequence(payload.get("rich_text"))
                    )
                )
        # This checks freshness against a trusted pin; it does not authenticate
        # an approver from prose or replace independently verified authorization.
        return (
            actual_task == task
            and gate.get("name") == "Approved"
            and status.get("name") in self.statuses
            and page.get("archived") is False
            and page.get("in_trash") is False
            and headings.count(self.heading) == 1
            and contract_digest(blocks) == self.digest
        )


class ApprovedContractReader:
    """Compare a trusted snapshot with the complete current Notion contract."""

    def __init__(self, client, *, heading, monotonic):
        self.client = client
        self.heading = heading
        self.monotonic = monotonic

    def current(self, task, page, revision):
        reader = NotionTaskReader(
            self.client,
            page,
            revision_heading=self.heading,
            approved_digest=revision,
            eligible_statuses=frozenset({"In Progress"}),
        )
        return reader.current(task, ReadBudget(15, self.monotonic))
