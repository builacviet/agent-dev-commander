"""Layer: Infrastructure.
Responsibility: Bounded, read-only CI evidence client boundary; no live transport.
Dependencies: CI application errors and Python standard library.
"""

import json
import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from commander.application.ci_handoff.evidence import (
    EvidenceUnavailable,
    InvalidInput,
    TransientReadError,
)


@dataclass(frozen=True)
class ReadResponse:
    status: int
    body: bytes
    complete: bool = True


class IReadClient(Protocol):
    def read(self, resource: str, *, timeout: float, max_bytes: int) -> ReadResponse:
        """GET a relative provider resource, enforcing timeout and body bounds.

        A later authorized transport must implement these limits, complete body
        detection and authenticated provider routing. No implementation is wired
        here. Clients must not retry, follow foreign redirects or perform writes.
        """
        ...


def object_value(value: object) -> dict:
    if type(value) is not dict:
        raise EvidenceUnavailable("Malformed evidence object")
    return value


def integer(value: object) -> int:
    if type(value) is not int or value <= 0:
        raise EvidenceUnavailable("Malformed evidence identity")
    return value


def text(value: object) -> str:
    if type(value) is not str or not value or len(value) > 4096:
        raise EvidenceUnavailable("Malformed evidence text")
    return value


def sequence(value: object) -> list:
    if type(value) is not list:
        raise EvidenceUnavailable("Malformed evidence collection")
    return value


def decode_json(data: bytes) -> object:
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError
            result[key] = value
        return result

    def invalid_constant(value):
        raise ValueError

    try:
        return json.loads(
            data, object_pairs_hook=pairs, parse_constant=invalid_constant
        )
    except (ValueError, UnicodeError, RecursionError):
        raise EvidenceUnavailable("Malformed evidence JSON") from None


class ReadBudget:
    """One observation shares a deadline, 80 reads and an 8 MiB body budget."""

    def __init__(self, timeout: float, monotonic: Callable[[], float]):
        if (
            type(timeout) not in (int, float)
            or not math.isfinite(timeout)
            or not 0 < timeout <= 15
        ):
            raise InvalidInput("Invalid evidence read timeout")
        self.clock = monotonic
        self.last = self._time()
        self.deadline = self.last + timeout
        self.requests = 0
        self.bytes = 0

    def _time(self) -> float:
        value = self.clock()
        if (
            type(value) not in (int, float)
            or not math.isfinite(value)
            or value < getattr(self, "last", value)
        ):
            raise EvidenceUnavailable("Invalid evidence clock")
        self.last = value
        return value

    def remaining(self) -> float:
        value = self.deadline - self._time()
        if value <= 0:
            raise TransientReadError("Evidence observation deadline reached")
        return min(15.0, value)

    def charge(self, data: bytes, limit: int) -> None:
        if type(data) is not bytes or len(data) > limit:
            raise EvidenceUnavailable("Evidence body limit exceeded")
        self.bytes += len(data)
        if self.bytes > 8 * 1024 * 1024:
            raise EvidenceUnavailable("Evidence observation byte limit exceeded")
        self.remaining()

    def get(self, client: IReadClient, resource: str, *, limit=1024 * 1024) -> bytes:
        if not resource.startswith("/") or resource.startswith("//"):
            raise EvidenceUnavailable("Invalid provider resource")
        self.requests += 1
        if self.requests > 80:
            raise EvidenceUnavailable("Evidence request limit exceeded")
        try:
            result = client.read(resource, timeout=self.remaining(), max_bytes=limit)
        except (TimeoutError, ConnectionError, OSError):
            raise TransientReadError(
                "Evidence provider temporarily unavailable"
            ) from None
        self.remaining()
        if type(result) is not ReadResponse or type(result.status) is not int:
            raise EvidenceUnavailable("Malformed provider response")
        if result.status == 429 or 500 <= result.status <= 599:
            raise TransientReadError("Evidence provider temporarily unavailable")
        if result.status != 200 or result.complete is not True:
            raise EvidenceUnavailable("Evidence response unavailable or incomplete")
        self.charge(result.body, limit)
        return result.body

    def json(self, client: IReadClient, resource: str) -> dict:
        return object_value(decode_json(self.get(client, resource)))
