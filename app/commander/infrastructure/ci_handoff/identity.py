"""Layer: Infrastructure.
Responsibility: Dedicated Automation authentication and pinned provider identities.
Dependencies: Bounded HTTPS exchange, CI errors, standard library and OpenSSL.
"""

import base64
import json
import math
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from commander.application.ci_handoff.evidence import EvidenceUnavailable
from commander.infrastructure.ci_handoff import decode_json, object_value
from commander.infrastructure.ci_handoff.transport import (
    GITHUB,
    NOTION,
    Deadline,
    HttpsExchange,
    IHttpExchange,
    checked_exchange,
)

PERMISSIONS = {
    "actions": "read",
    "contents": "read",
    "pull_requests": "read",
    "metadata": "read",
}
EFFECT_PERMISSIONS = {**PERMISSIONS, "pull_requests": "write"}


class PermissionProfile(StrEnum):
    READ = "read"
    EFFECT = "effect"


_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"


def _positive(value):
    return type(value) is int and value > 0


def _wall(clock):
    value = clock()
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise EvidenceUnavailable("Invalid Automation clock")
    return value


def _credential(value):
    if (
        type(value) is not str
        or not 1 <= len(value) <= 8192
        or re.search(r"[^\x21-\x7e]", value)
    ):
        raise EvidenceUnavailable("Invalid Automation credential")
    return value


def _github_headers(token):
    return {
        "Authorization": "Bearer " + token,
        "User-Agent": "commander-ci-handoff",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
    }


def _notion_headers(token):
    return {
        "Authorization": "Bearer " + token,
        "User-Agent": "commander-ci-handoff",
        "Accept": "application/json",
        "Notion-Version": "2022-06-28",
        "Content-Type": "application/json",
    }


@dataclass(frozen=True)
class AutomationGitHubConfig:
    app_id: int
    installation_id: int
    account_id: int
    account: str
    repository: str
    repository_id: int
    app_slug: str
    bot_id: int
    pem_path: Path = field(repr=False)

    def __post_init__(self):
        if (
            not all(
                _positive(v)
                for v in (
                    self.app_id,
                    self.installation_id,
                    self.account_id,
                    self.repository_id,
                    self.bot_id,
                )
            )
            or self.repository != "builacviet/agent-dev-commander"
            or self.account != "builacviet"
            or type(self.app_slug) is not str
            or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", self.app_slug)
            or self.app_slug in ("builacviet-wfc-coder", "wf-teamlead")
            or not isinstance(self.pem_path, Path)
            or not self.pem_path.is_absolute()
        ):
            raise EvidenceUnavailable("Invalid dedicated Automation configuration")


class IJwtSigner(Protocol):
    def __call__(self, message: bytes, *, timeout: float) -> bytes: ...


class OpenSSLSigner:
    def __init__(self, pem_path: Path):
        self.path = pem_path

    def __call__(self, message: bytes, *, timeout: float) -> bytes:
        Deadline(timeout)
        try:
            path = self.path.resolve(strict=True)
            if (
                path != self.path
                or not path.is_file()
                or path != Path("/run/secrets/github-automation-app.pem")
            ):
                raise ValueError
            result = subprocess.run(
                ["openssl", "dgst", "-sha256", "-sign", str(path)],
                input=message,
                capture_output=True,
                check=True,
                timeout=timeout,
            )
            if not 128 <= len(result.stdout) <= 1024:
                raise ValueError
            return result.stdout
        except (OSError, ValueError, subprocess.SubprocessError):
            raise EvidenceUnavailable("Automation signing unavailable") from None


@dataclass(frozen=True)
class GitHubIdentity:
    repository: str
    _token: str = field(repr=False)
    expires_at: float
    _wall_clock: Callable[[], float] = field(
        default=time.time, repr=False, compare=False
    )

    bot_id: int = 0
    profile: PermissionProfile = PermissionProfile.READ

    def headers(self) -> dict[str, str]:
        if _wall(self._wall_clock) >= self.expires_at:
            raise EvidenceUnavailable("Automation token expired")
        return _github_headers(self._token)


@dataclass(frozen=True)
class NotionIdentity:
    bot_id: str
    _token: str = field(repr=False)
    effect_page: str | None = None

    def headers(self) -> dict[str, str]:
        return _notion_headers(self._token)


def _json(exchange, url, headers, deadline, *, data=None, status=200):
    reply = checked_exchange(
        exchange,
        url,
        headers=headers,
        data=data,
        deadline=deadline,
        max_bytes=1024 * 1024,
    )
    if reply.status != status:
        raise EvidenceUnavailable("Automation authentication unavailable")
    return object_value(decode_json(reply.body))


def authenticate_github(
    config: AutomationGitHubConfig,
    *,
    timeout: float,
    profile: PermissionProfile = PermissionProfile.READ,
    exchange: IHttpExchange | None = None,
    signer: IJwtSigner | None = None,
    clock: Callable[[], float] = time.monotonic,
    wall_clock: Callable[[], float] = time.time,
) -> GitHubIdentity:
    """Authenticate once, without retries; only installation token issuance POSTs.

    Configuration pins must come from independently verified activation evidence.
    No environment lookup, live call or secret access occurs at import time.
    """
    if type(config) is not AutomationGitHubConfig:
        raise EvidenceUnavailable("Invalid dedicated Automation configuration")
    if type(profile) is not PermissionProfile:
        raise EvidenceUnavailable("Invalid Automation permission profile")
    permissions = (
        PERMISSIONS if profile is PermissionProfile.READ else EFFECT_PERMISSIONS
    )
    deadline = Deadline(timeout, clock)
    exchange = exchange or HttpsExchange()
    signer = signer or OpenSSLSigner(config.pem_path)
    now = int(_wall(wall_clock))

    def encode(data):
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")

    message = (
        encode(b'{"alg":"RS256","typ":"JWT"}')
        + "."
        + encode(
            json.dumps(
                {"iat": now - 60, "exp": now + 540, "iss": str(config.app_id)},
                separators=(",", ":"),
            ).encode()
        )
    )
    try:
        signature = signer(message.encode(), timeout=deadline.remaining())
    except (OSError, ValueError, subprocess.SubprocessError):
        raise EvidenceUnavailable("Automation signing unavailable") from None
    deadline.remaining()
    if type(signature) is not bytes or not 128 <= len(signature) <= 1024:
        raise EvidenceUnavailable("Invalid Automation signature")
    headers = _github_headers(message + "." + encode(signature))
    app = _json(exchange, GITHUB + "/app", headers, deadline)
    if (
        type(app.get("id")) is not int
        or app["id"] != config.app_id
        or app.get("slug") != config.app_slug
    ):
        raise EvidenceUnavailable("Automation App identity mismatch")
    installation = _json(
        exchange, GITHUB + f"/repos/{config.repository}/installation", headers, deadline
    )
    account = object_value(installation.get("account"))
    if (
        type(installation.get("id")) is not int
        or installation["id"] != config.installation_id
        or type(installation.get("app_id")) is not int
        or installation["app_id"] != config.app_id
        or installation.get("app_slug") != config.app_slug
        or installation.get("repository_selection") != "selected"
        or "suspended_at" not in installation
        or installation["suspended_at"] is not None
        or installation.get("permissions") != permissions
        or type(account.get("id")) is not int
        or account["id"] != config.account_id
        or account.get("login") != config.account
        or account.get("type") not in ("User", "Organization")
    ):
        raise EvidenceUnavailable("Automation installation scope mismatch")
    issued = _json(
        exchange,
        GITHUB + f"/app/installations/{config.installation_id}/access_tokens",
        headers,
        deadline,
        data=json.dumps(
            {"repository_ids": [config.repository_id], "permissions": permissions}
        ).encode(),
        status=201,
    )
    repositories = issued.get("repositories")
    if (
        issued.get("permissions") != permissions
        or issued.get("repository_selection") != "selected"
        or type(repositories) is not list
        or len(repositories) != 1
    ):
        raise EvidenceUnavailable("Automation token scope mismatch")
    repository = object_value(repositories[0])
    if (
        type(repository.get("id")) is not int
        or repository["id"] != config.repository_id
        or repository.get("full_name") != config.repository
    ):
        raise EvidenceUnavailable("Automation token repository mismatch")
    token = _credential(issued.get("token"))
    try:
        raw_expiry = issued["expires_at"]
        if type(raw_expiry) is not str or not re.fullmatch(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", raw_expiry
        ):
            raise ValueError
        expiry = (
            datetime.strptime(raw_expiry, "%Y-%m-%dT%H:%M:%SZ")
            .replace(tzinfo=UTC)
            .timestamp()
        )
        if not 0 < expiry - _wall(wall_clock) <= 3600:
            raise ValueError
    except (KeyError, ValueError, OverflowError):
        raise EvidenceUnavailable("Invalid Automation token expiry") from None
    identity = GitHubIdentity(
        config.repository, token, expiry, wall_clock, config.bot_id, profile
    )
    # Installation tokens do not support /user. Bind the public bot lookup to
    # the already authenticated App slug, then verify its independently pinned ID.
    bot = _json(
        exchange,
        GITHUB + f"/users/{config.app_slug}[bot]",
        identity.headers(),
        deadline,
    )
    if (
        type(bot.get("id")) is not int
        or bot["id"] != config.bot_id
        or bot.get("login") != config.app_slug + "[bot]"
        or bot.get("type") != "Bot"
    ):
        raise EvidenceUnavailable("Automation bot identity mismatch")
    repo = _json(
        exchange, GITHUB + f"/repos/{config.repository}", identity.headers(), deadline
    )
    if (
        type(repo.get("id")) is not int
        or repo["id"] != config.repository_id
        or repo.get("full_name") != config.repository
    ):
        raise EvidenceUnavailable("Automation repository identity mismatch")
    deadline.remaining()
    return identity


def authenticate_notion(
    token: str,
    *,
    expected_bot_id: str,
    timeout,
    exchange=None,
    clock=time.monotonic,
    effect_page: str | None = None,
):
    token = _credential(token)
    if type(expected_bot_id) is not str or not re.fullmatch(_UUID, expected_bot_id):
        raise EvidenceUnavailable("Pinned Automation Notion identity required")
    if effect_page is not None and (
        type(effect_page) is not str or not re.fullmatch(_UUID, effect_page)
    ):
        raise EvidenceUnavailable("Invalid Automation effect page")
    deadline = Deadline(timeout, clock)
    bot = _json(
        exchange or HttpsExchange(),
        NOTION + "/v1/users/me",
        _notion_headers(token),
        deadline,
    )
    if (
        bot.get("id") != expected_bot_id
        or bot.get("type") != "bot"
        or bot.get("name") != "AW Automation"
    ):
        raise EvidenceUnavailable("Automation Notion identity mismatch")
    return NotionIdentity(expected_bot_id, token, effect_page)
