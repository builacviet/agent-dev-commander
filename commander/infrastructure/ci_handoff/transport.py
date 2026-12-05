"""Layer: Infrastructure.
Responsibility: Bounded read-only provider routing and deadline-limited HTTPS exchanges.
Dependencies: CI read contracts and Python standard library; no runtime wiring.
"""

import http.client
import json
import math
import multiprocessing
import re
import select
import socket
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import parse_qsl, urlsplit

from commander.application.ci_handoff.evidence import (
    EvidenceUnavailable,
    TransientReadError,
)
from commander.infrastructure.ci_handoff import ReadResponse

GITHUB = "https://api.github.com"
NOTION = "https://api.notion.com"
MAX_BODY = 8 * 1024 * 1024
_ID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"


@dataclass(frozen=True)
class HttpReply:
    status: int
    body: bytes = field(repr=False)
    complete: bool = True
    location: str | None = field(default=None, repr=False)


class IHttpExchange(Protocol):
    def __call__(
        self,
        url: str,
        *,
        headers: dict[str, str],
        data: bytes | None,
        timeout: float,
        max_bytes: int,
    ) -> HttpReply: ...


class IProviderIdentity(Protocol):
    def headers(self) -> dict[str, str]: ...


class IGitHubIdentity(IProviderIdentity, Protocol):
    @property
    def repository(self) -> str: ...


class Deadline:
    def __init__(self, timeout: float, clock: Callable[[], float] = time.monotonic):
        if (
            type(timeout) not in (int, float)
            or not math.isfinite(timeout)
            or not 0 < timeout <= 15
        ):
            raise EvidenceUnavailable("Invalid transport timeout")
        self.clock = clock
        self.last = self._now()
        self.end = self.last + timeout

    def _now(self) -> float:
        value = self.clock()
        if (
            type(value) not in (int, float)
            or not math.isfinite(value)
            or value < getattr(self, "last", value)
        ):
            raise EvidenceUnavailable("Invalid transport clock")
        self.last = value
        return value

    def remaining(self) -> float:
        value = self.end - self._now()
        if value <= 0:
            raise TransientReadError("Transport deadline reached")
        return value


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _https_worker(channel, url, headers, data, timeout, max_bytes):
    """One disposable worker bounds DNS/TLS as well as slow response bodies.

    No proxy environment, retries, stderr diagnostics or redirect following.
    The parent owns the total deadline and bounds IPC before decoding it.
    """
    try:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _NoRedirect()
        )
        request = urllib.request.Request(
            url, headers=headers, data=data, method="GET" if data is None else "POST"
        )
        try:
            response = opener.open(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            status = response.code
            location = response.headers.get("Location")
            # Never read error bodies; they can contain sensitive diagnostics.
            body = response.read(max_bytes + 1) if status in (200, 201) else b""
            length = response.headers.get("Content-Length")
            complete = status not in (200, 201) or (
                len(body) <= max_bytes
                and (
                    length is None or (length.isdecimal() and int(length) == len(body))
                )
            )
            if (
                status in (200, 201)
                and response.headers.get("Content-Encoding", "identity") != "identity"
            ):
                complete = False
            if location is not None and len(location) > 8192:
                raise ValueError
            payload = json.dumps([status, body.hex(), complete, location]).encode()
            channel.sendall(payload)
    except (OSError, ValueError, urllib.error.URLError, http.client.HTTPException):
        # EOF becomes a sanitized unavailable response in the parent.
        return
    finally:
        channel.close()


class HttpsExchange:
    """Internal wire callable; callers enforce all endpoint and auth policies.

    A spawned, disposable process permits a hard parent deadline even while
    platform DNS resolution blocks. No process exists until an explicit call.
    This is deadline containment, not a credential isolation boundary.
    """

    def __call__(self, url, *, headers, data, timeout, max_bytes):
        deadline = Deadline(timeout)
        if type(max_bytes) is not int or not 0 < max_bytes <= MAX_BODY:
            raise EvidenceUnavailable("Invalid transport body bound")
        parent, child = socket.socketpair()
        process = multiprocessing.get_context("spawn").Process(
            target=_https_worker,
            args=(child, url, headers, data, deadline.remaining(), max_bytes),
            daemon=True,
        )
        started = False
        try:
            process.start()
            started = True
            child.close()
            parent.setblocking(False)
            chunks, size = [], 0
            while True:
                if not select.select([parent], [], [], deadline.remaining())[0]:
                    raise TransientReadError("Transport deadline reached")
                chunk = parent.recv(min(65536, 2 * max_bytes + 16384 - size + 1))
                if not chunk:
                    break
                size += len(chunk)
                if size > 2 * max_bytes + 16384:
                    raise EvidenceUnavailable("Transport body bound exceeded")
                chunks.append(chunk)
            deadline.remaining()
            status, body, complete, location = json.loads(b"".join(chunks))
            return HttpReply(status, bytes.fromhex(body), complete, location)
        except (OSError, ValueError, TypeError):
            raise TransientReadError("HTTPS exchange unavailable") from None
        finally:
            parent.close()
            child.close()
            if started:
                # Do not wait for a hung DNS/TLS worker or leave it running.
                if process.is_alive():
                    process.kill()
                process.join()
                process.close()


def checked_exchange(exchange, url, *, headers, deadline, max_bytes, data=None):
    try:
        reply = exchange(
            url,
            headers=headers,
            data=data,
            timeout=deadline.remaining(),
            max_bytes=max_bytes,
        )
    except (TimeoutError, ConnectionError, OSError):
        raise TransientReadError("Provider transport unavailable") from None
    deadline.remaining()
    if (
        type(reply) is not HttpReply
        or type(reply.status) is not int
        or not 100 <= reply.status <= 599
        or type(reply.body) is not bytes
        or len(reply.body) > max_bytes
        or reply.complete is not True
    ):
        raise EvidenceUnavailable("Incomplete or oversized provider response")
    return reply


def _resource(resource):
    if (
        type(resource) is not str
        or len(resource) > 8192
        or re.search(r"[^\x21-\x7e]|[\\#%]", resource)
    ):
        raise EvidenceUnavailable("Invalid provider resource")
    parsed = urlsplit(resource)
    if (
        parsed.scheme
        or parsed.netloc
        or not resource.startswith("/")
        or resource.startswith("//")
        or any(p in (".", "..", "") for p in parsed.path[1:].split("/"))
    ):
        raise EvidenceUnavailable("Invalid provider resource")
    query = parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=True)
    if len(dict(query)) != len(query):
        raise EvidenceUnavailable("Repeated query parameter")
    return parsed.path, dict(query)


def _query(query, allowed):
    if set(query) - allowed:
        raise EvidenceUnavailable("Unsupported provider query")
    for key, value in query.items():
        if key in ("page", "per_page", "page_size"):
            if not re.fullmatch(r"[1-9][0-9]{0,2}", value) or int(value) > (
                10 if key == "page" else 100
            ):
                raise EvidenceUnavailable("Invalid provider pagination")
        elif key in ("head_sha", "ref"):
            if not re.fullmatch(r"[0-9a-f]{40}", value):
                raise EvidenceUnavailable("Invalid provider commit")
        elif key == "event" and value != "pull_request":
            raise EvidenceUnavailable("Unsupported provider event")
        elif key == "start_cursor" and not re.fullmatch(_ID, value):
            raise EvidenceUnavailable("Invalid provider cursor")


class GitHubReadClient:
    def __init__(
        self,
        identity: IGitHubIdentity,
        *,
        exchange: IHttpExchange | None = None,
        trusted_log_hosts: frozenset[str] = frozenset(),
        clock: Callable[[], float] = time.monotonic,
    ):
        # Trusted composition injects the session returned by authenticate_github;
        # transport neither selects credentials nor falls back to another actor.
        if getattr(identity, "repository", None) != "builacviet/agent-dev-commander":
            raise EvidenceUnavailable("Approved Automation repository required")
        if type(trusted_log_hosts) is not frozenset or any(
            type(host) is not str
            or not re.fullmatch(r"[a-z0-9]+(?:[.-][a-z0-9]+)*", host)
            or host in ("api.github.com", "api.notion.com")
            for host in trusted_log_hosts
        ):
            raise EvidenceUnavailable("Invalid signed log host policy")
        self.identity, self.exchange = identity, exchange or HttpsExchange()
        self.hosts, self.clock = trusted_log_hosts, clock

    def read(self, resource: str, *, timeout: float, max_bytes: int) -> ReadResponse:
        deadline = Deadline(timeout, self.clock)
        if type(max_bytes) is not int or not 0 < max_bytes <= MAX_BODY:
            raise EvidenceUnavailable("Invalid transport body bound")
        try:
            path, query = _resource(resource)
        except ValueError:
            raise EvidenceUnavailable("Invalid provider resource") from None
        root = "/repos/" + self.identity.repository
        suffix = path.removeprefix(root)
        routes = (
            (
                r"/pulls/[1-9][0-9]*|/git/ref/heads/main|/git/commits/[0-9a-f]{40}|/actions/workflows/[1-9][0-9]*|/actions/jobs/[1-9][0-9]*/logs",
                set(),
            ),
            (r"/contents/\.github/workflows/ci\.yml", {"ref"}),
            (
                r"/actions/workflows/[1-9][0-9]*/runs",
                {"event", "head_sha", "page", "per_page"},
            ),
            (
                r"/actions/runs/[1-9][0-9]*/attempts/[1-9][0-9]*/jobs",
                {"page", "per_page"},
            ),
        )
        allowed = next(
            (
                keys
                for pattern, keys in routes
                if path.startswith(root + "/") and re.fullmatch(pattern, suffix)
            ),
            None,
        )
        if allowed is None:
            raise EvidenceUnavailable("Unapproved GitHub resource")
        _query(query, allowed)
        headers = self.identity.headers()
        reply = checked_exchange(
            self.exchange,
            GITHUB + resource,
            headers=headers,
            deadline=deadline,
            max_bytes=max_bytes,
        )
        if reply.status == 302 and re.fullmatch(
            r"/actions/jobs/[1-9][0-9]*/logs", suffix
        ):
            try:
                target = urlsplit(reply.location)
                safe = (
                    type(reply.location) is str
                    and len(reply.location) <= 8192
                    and not re.search(r"[\x00-\x20\x7f\\]", reply.location)
                    and target.scheme == "https"
                    and target.hostname in self.hosts
                    and target.netloc == target.hostname
                    and not target.fragment
                    and target.path.startswith("/")
                )
            except (TypeError, ValueError):
                safe = False
            if not safe:
                raise EvidenceUnavailable("Untrusted signed log redirect")
            reply = checked_exchange(
                self.exchange,
                reply.location,
                headers={},
                deadline=deadline,
                max_bytes=max_bytes,
            )
        if 300 <= reply.status <= 399:
            raise EvidenceUnavailable("Provider redirect rejected")
        return ReadResponse(reply.status, reply.body, reply.complete)


class NotionReadClient:
    def __init__(
        self,
        identity: IProviderIdentity,
        *,
        page: str,
        approved_blocks: frozenset[str] = frozenset(),
        exchange: IHttpExchange | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        if (
            not callable(getattr(identity, "headers", None))
            or type(page) is not str
            or not re.fullmatch(r"[0-9a-f]{32}|" + _ID, page)
            or type(approved_blocks) is not frozenset
            or any(
                type(block) is not str or not re.fullmatch(_ID, block)
                for block in approved_blocks
            )
        ):
            raise EvidenceUnavailable("Invalid approved Notion resources")
        self.identity, self.page, self.blocks = identity, page, approved_blocks
        self.exchange, self.clock = exchange or HttpsExchange(), clock

    def read(self, resource: str, *, timeout: float, max_bytes: int) -> ReadResponse:
        deadline = Deadline(timeout, self.clock)
        if type(max_bytes) is not int or not 0 < max_bytes <= MAX_BODY:
            raise EvidenceUnavailable("Invalid transport body bound")
        try:
            path, query = _resource(resource)
        except ValueError:
            raise EvidenceUnavailable("Invalid provider resource") from None
        if path == f"/v1/pages/{self.page}":
            _query(query, set())
        elif any(
            path == f"/v1/blocks/{block}/children"
            for block in self.blocks | {self.page}
        ):
            _query(query, {"page_size", "start_cursor"})
        else:
            raise EvidenceUnavailable("Unapproved Notion resource")
        reply = checked_exchange(
            self.exchange,
            NOTION + resource,
            headers=self.identity.headers(),
            deadline=deadline,
            max_bytes=max_bytes,
        )
        if 300 <= reply.status <= 399:
            raise EvidenceUnavailable("Provider redirect rejected")
        return ReadResponse(reply.status, reply.body, reply.complete)
