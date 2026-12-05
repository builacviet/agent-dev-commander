"""Offline transport/identity boundary tests; all credentials are synthetic."""

import json
import multiprocessing
import socket
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from commander.application.ci_handoff.evidence import (
    EvidenceUnavailable,
    TransientReadError,
)
from commander.infrastructure.ci_handoff import ReadBudget
from commander.infrastructure.ci_handoff.github import (
    GitHubEvidenceReader,
    WorkflowTrust,
)
from commander.infrastructure.ci_handoff.identity import (
    PERMISSIONS,
    AutomationGitHubConfig,
    OpenSSLSigner,
    authenticate_github,
    authenticate_notion,
)
from commander.infrastructure.ci_handoff.transport import (
    GITHUB,
    NOTION,
    GitHubReadClient,
    HttpReply,
    HttpsExchange,
    NotionReadClient,
    _https_worker,
)

NOW = 1800000000
PAGE = "00000000-0000-0000-0000-000000000001"
BLOCK = "00000000-0000-0000-0000-000000000002"
BOT = "00000000-0000-0000-0000-000000000003"
REPO = "builacviet/agent-dev-commander"
ROOT = "/repos/" + REPO
# Deliberately synthetic, public test markers; never actual auth material.
TOKEN = "synthetic-test-marker"
CONFIG = AutomationGitHubConfig(
    101,
    102,
    103,
    "builacviet",
    REPO,
    104,
    "synthetic-automation",
    105,
    Path("/synthetic/automation.pem"),
)


class Wire:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, url, **kwargs):
        self.calls.append((url, kwargs))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def response(body, status=200):
    return HttpReply(status, json.dumps(body).encode())


def auth_replies():
    return [
        response({"id": 101, "slug": "synthetic-automation"}),
        response(
            {
                "id": 102,
                "app_id": 101,
                "app_slug": "synthetic-automation",
                "repository_selection": "selected",
                "suspended_at": None,
                "permissions": PERMISSIONS,
                "account": {"id": 103, "login": "builacviet", "type": "User"},
            }
        ),
        response(
            {
                "token": TOKEN,
                "permissions": PERMISSIONS,
                "repository_selection": "selected",
                "repositories": [{"id": 104, "full_name": REPO}],
                "expires_at": datetime.fromtimestamp(NOW + 3500, UTC).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                ),
            },
            201,
        ),
        response({"id": 105, "login": "synthetic-automation[bot]", "type": "Bot"}),
        response({"id": 104, "full_name": REPO}),
    ]


def github(wire=None, clock=lambda: 0):
    return authenticate_github(
        CONFIG,
        timeout=15,
        exchange=wire or Wire(auth_replies()),
        signer=lambda *a, **k: b"s" * 256,
        clock=clock,
        wall_clock=lambda: NOW,
    )


def notion():
    return authenticate_notion(
        TOKEN,
        expected_bot_id=BOT,
        timeout=15,
        exchange=Wire([response({"id": BOT, "type": "bot", "name": "AW Automation"})]),
    )


def test_auth_scope_and_jwt():
    wire = Wire(auth_replies())
    identity = github(wire)
    assert identity.repository == REPO
    assert TOKEN not in repr(identity)
    assert [call[0] for call in wire.calls] == [
        GITHUB + "/app",
        GITHUB + ROOT + "/installation",
        GITHUB + "/app/installations/102/access_tokens",
        GITHUB + "/users/synthetic-automation[bot]",
        GITHUB + ROOT,
    ]
    posts = [kw for _, kw in wire.calls if kw["data"] is not None]
    assert len(posts) == 1
    assert json.loads(posts[0]["data"]) == {
        "repository_ids": [104],
        "permissions": PERMISSIONS,
    }
    assert all(0 < kw["timeout"] <= 15 for _, kw in wire.calls)
    assert identity.headers()["Authorization"] == "Bearer " + TOKEN


@pytest.mark.parametrize(
    "index,patch",
    [
        (0, {"id": 999}),
        (0, {"slug": "wf-teamlead"}),
        (1, {"id": 999}),
        (1, {"app_id": 999}),
        (1, {"app_slug": "other"}),
        (1, {"repository_selection": "all"}),
        (1, {"suspended_at": "yes"}),
        (1, {"account": {"id": 999, "login": "builacviet"}}),
        (1, {"permissions": {**PERMISSIONS, "contents": "write"}}),
        (2, {"permissions": {**PERMISSIONS, "issues": "write"}}),
        (2, {"repository_selection": "all"}),
        (2, {"repositories": []}),
        (2, {"repositories": [{"id": 999, "full_name": REPO}]}),
        (2, {"repositories": [{"id": 104, "full_name": "other/repo"}]}),
        (2, {"repositories": [{"id": 104, "full_name": REPO}] * 2}),
        (2, {"token": "bad\nheader"}),
        (2, {"expires_at": "bad"}),
        (2, {"expires_at": "2099-01-01T00:00:00Z"}),
        (2, {"expires_at": "2000-01-01T00:00:00Z"}),
        (3, {"id": 999}),
        (3, {"type": "User"}),
        (3, {"login": "wf-teamlead[bot]"}),
        (4, {"id": 999}),
        (4, {"full_name": "other/repo"}),
    ],
)
def test_auth_rejects_wrong_identity_and_scope(index, patch):
    replies = auth_replies()
    raw = json.loads(replies[index].body)
    replies[index] = response({**raw, **patch}, replies[index].status)
    wire = Wire(replies)
    with pytest.raises(EvidenceUnavailable):
        github(wire)
    assert len(wire.calls) == index + 1


@pytest.mark.parametrize(
    "patch",
    [
        {"app_slug": "wf-teamlead"},
        {"app_slug": "builacviet-wfc-coder"},
        {"app_id": True},
        {"repository": "other/repo"},
        {"account": "other"},
        {"bot_id": 0},
        {"pem_path": Path("relative")},
    ],
)
def test_invalid_configuration(patch):
    with pytest.raises(EvidenceUnavailable):
        replace(CONFIG, **patch)


def test_notion_identity_and_expiry():
    identity = notion()
    assert TOKEN not in repr(identity)
    assert identity.headers()["Authorization"] == "Bearer " + TOKEN
    for raw in (
        {"id": PAGE, "type": "bot", "name": "AW Automation"},
        {"id": BOT, "type": "person", "name": "AW Automation"},
        {"id": BOT, "type": "bot", "name": "AW Coder"},
    ):
        with pytest.raises(EvidenceUnavailable):
            authenticate_notion(
                TOKEN, expected_bot_id=BOT, timeout=1, exchange=Wire([response(raw)])
            )
    with pytest.raises(EvidenceUnavailable):
        replace(github(), _wall_clock=lambda: NOW + 4000).headers()


@pytest.mark.parametrize(
    "resource",
    [
        ROOT + "/pulls/7",
        ROOT + "/git/ref/heads/main",
        ROOT + "/git/commits/" + "a" * 40,
        ROOT + "/actions/workflows/12",
        ROOT + "/contents/.github/workflows/ci.yml?ref=" + "a" * 40,
        ROOT
        + "/actions/workflows/12/runs?event=pull_request&head_sha="
        + "a" * 40
        + "&page=1&per_page=100",
        ROOT + "/actions/runs/12/attempts/2/jobs?page=1&per_page=100",
        ROOT + "/actions/jobs/12/logs",
    ],
)
def test_github_read_contract(resource):
    wire = Wire([HttpReply(200, b"complete")])
    client = GitHubReadClient(github(), exchange=wire)
    assert ReadBudget(1, lambda: 0).get(client, resource) == b"complete"
    assert wire.calls[0][0] == GITHUB + resource
    assert wire.calls[0][1]["data"] is None


@pytest.mark.parametrize(
    "resource",
    [
        "https://evil.example/x",
        "//evil.example/x",
        ROOT + "/../pulls/7",
        ROOT + "/%2e%2e/pulls/7",
        ROOT + "/pulls/7#fragment",
        ROOT + "/pulls/7\n",
        ROOT + "/pulls\\7",
        ROOT + "/pulls//7",
        "/repos/other/repo/pulls/7",
        ROOT + "/issues/7/comments",
        ROOT + "/pulls/7?token=x",
        ROOT + "/pulls/7?page=1",
        ROOT + "/actions/workflows/1/runs?page=1&page=2",
        ROOT + "/actions/workflows/1/runs?page=11",
        ROOT + "/actions/workflows/1/runs?event=push",
        ROOT + "/actions/workflows/1/runs?per_page=101",
        ROOT + "/actions/workflows/1/runs?head_sha=bad",
        ROOT + "/actions/workflows/1/runs?bare",
    ],
)
def test_invalid_routes_do_not_call_wire(resource):
    wire = Wire([])
    with pytest.raises(EvidenceUnavailable):
        GitHubReadClient(github(), exchange=wire).read(
            resource, timeout=1, max_bytes=100
        )
    assert wire.calls == []


@pytest.mark.parametrize(
    "resource",
    [
        f"/v1/pages/{PAGE}",
        f"/v1/blocks/{PAGE}/children?page_size=100",
        f"/v1/blocks/{BLOCK}/children?page_size=100&start_cursor={BOT}",
    ],
)
def test_pinned_notion_resources(resource):
    wire = Wire([HttpReply(200, b"{}")])
    client = NotionReadClient(
        notion(), page=PAGE, approved_blocks=frozenset({BLOCK}), exchange=wire
    )
    assert ReadBudget(1, lambda: 0).get(client, resource) == b"{}"
    assert wire.calls[0][0] == NOTION + resource


@pytest.mark.parametrize(
    "resource",
    [
        f"/v1/pages/{BLOCK}",
        f"/v1/blocks/{BOT}/children",
        "/v1/users/me",
        "/v1/search",
        f"/v1/pages/{PAGE}?page_size=1",
        f"/v1/blocks/{PAGE}/children?start_cursor=bad",
    ],
)
def test_unapproved_notion_resources(resource):
    wire = Wire([])
    with pytest.raises(EvidenceUnavailable):
        NotionReadClient(notion(), page=PAGE, exchange=wire).read(
            resource, timeout=1, max_bytes=100
        )
    assert wire.calls == []


def test_log_redirect_strips_auth_and_shares_deadline():
    now = [0]

    class SlowWire(Wire):
        def __call__(self, *args, **kwargs):
            result = super().__call__(*args, **kwargs)
            now[0] += 0.25
            return result

    wire = SlowWire(
        [
            HttpReply(
                302, b"", location="https://logs.example.test/a?synthetic-signature=x"
            ),
            HttpReply(200, b"log"),
        ]
    )
    client = GitHubReadClient(
        github(),
        exchange=wire,
        trusted_log_hosts=frozenset({"logs.example.test"}),
        clock=lambda: now[0],
    )
    assert (
        client.read(ROOT + "/actions/jobs/1/logs", timeout=1, max_bytes=100).body
        == b"log"
    )
    assert wire.calls[1][1]["headers"] == {}
    assert wire.calls[1][1]["timeout"] == 0.75


@pytest.mark.parametrize(
    "location",
    [
        None,
        "http://logs.example.test/a",
        "https://unknown.test/a",
        "https://logs.example.test.evil/a",
        "https://user@logs.example.test/a",
        "https://logs.example.test:444/a",
        "https://logs.example.test/a#x",
        "https://logs.example.test/a\n",
        "https://logs.example.test\\@evil.test/a",
        "/relative",
        "https://logs.example.test:443/a",
    ],
)
def test_unsafe_log_redirect(location):
    wire = Wire([HttpReply(302, b"", location=location)])
    with pytest.raises(EvidenceUnavailable):
        GitHubReadClient(
            github(), exchange=wire, trusted_log_hosts=frozenset({"logs.example.test"})
        ).read(ROOT + "/actions/jobs/1/logs", timeout=1, max_bytes=100)
    assert len(wire.calls) == 1


def test_redirects_never_chain_and_normal_redirects_rejected():
    for resource in (ROOT + "/pulls/1", ROOT + "/actions/jobs/1/logs"):
        wire = Wire([HttpReply(302, b"", location="https://logs.example.test/a")] * 2)
        with pytest.raises(EvidenceUnavailable):
            GitHubReadClient(
                github(),
                exchange=wire,
                trusted_log_hosts=frozenset({"logs.example.test"}),
            ).read(resource, timeout=1, max_bytes=100)
        assert len(wire.calls) == (2 if resource.endswith("logs") else 1)


@pytest.mark.parametrize(
    "reply",
    [
        HttpReply(200, b"partial", False),
        HttpReply(200, b"x" * 101),
        HttpReply(200, "bad"),
        HttpReply(True, b""),
        object(),
    ],
)
def test_incomplete_and_malformed_responses(reply):
    with pytest.raises(EvidenceUnavailable):
        GitHubReadClient(github(), exchange=Wire([reply])).read(
            ROOT + "/pulls/1", timeout=1, max_bytes=100
        )


@pytest.mark.parametrize("timeout", [0, -1, 16, float("nan"), float("inf"), True])
def test_invalid_time_budget(timeout):
    wire = Wire([])
    with pytest.raises(EvidenceUnavailable):
        GitHubReadClient(github(), exchange=wire).read(
            ROOT + "/pulls/1", timeout=timeout, max_bytes=100
        )
    assert not wire.calls


def test_late_response_and_sanitized_errors():
    now = [0]

    def slow(*args, **kwargs):
        now[0] = 2
        return HttpReply(200, b"late")

    with pytest.raises(TransientReadError):
        GitHubReadClient(github(), exchange=slow, clock=lambda: now[0]).read(
            ROOT + "/pulls/1", timeout=1, max_bytes=100
        )
    for reply in (TimeoutError(TOKEN), OSError(TOKEN)):
        wire = Wire([reply])
        with pytest.raises(TransientReadError) as caught:
            GitHubReadClient(github(), exchange=wire).read(
                ROOT + "/pulls/1", timeout=1, max_bytes=100
            )
        assert TOKEN not in str(caught.value)
        assert caught.value.__suppress_context__
        assert len(wire.calls) == 1
    for status in (403, 429, 500):
        wire = Wire([HttpReply(status, b"sanitized")])
        with pytest.raises((EvidenceUnavailable, TransientReadError)):
            ReadBudget(1, lambda: 0).get(
                GitHubReadClient(github(), exchange=wire), ROOT + "/pulls/1"
            )
        assert len(wire.calls) == 1


def test_existing_evidence_reader_pagination_compatibility():
    wire = Wire([response({"total_count": 1, "jobs": [{"id": 1}]})])
    reader = GitHubEvidenceReader(
        GitHubReadClient(github(), exchange=wire), WorkflowTrust(1, "a" * 40), None
    )
    assert reader._pages(
        ROOT + "/actions/runs/1/attempts/1/jobs", "jobs", ReadBudget(1, lambda: 0)
    ) == ({"id": 1},)


def test_auth_malformed_and_sanitized_failures():
    for reply in (
        HttpReply(200, b'{"id":1,"id":2}'),
        HttpReply(200, b"{"),
        HttpReply(200, b"[]"),
        HttpReply(302, b"", location="https://signed.example/" + TOKEN),
        HttpReply(403, TOKEN.encode()),
    ):
        with pytest.raises(EvidenceUnavailable) as caught:
            github(Wire([reply]))
        assert TOKEN not in str(caught.value)


def test_openssl_uses_injected_synthetic_io(monkeypatch):
    from commander.infrastructure.ci_handoff import identity

    path = Path("/run/secrets/github-automation-app.pem")
    monkeypatch.setattr(Path, "resolve", lambda self, **kw: self)
    monkeypatch.setattr(Path, "is_file", lambda self: True)
    calls = []

    def run(args, **kw):
        calls.append((args, kw))
        return type("Result", (), {"stdout": b"s" * 256})()

    monkeypatch.setattr(identity.subprocess, "run", run)
    assert OpenSSLSigner(path)(b"synthetic-message", timeout=1) == b"s" * 256
    assert calls[0][0][:4] == ["openssl", "dgst", "-sha256", "-sign"]
    assert calls[0][1]["timeout"] == 1
    with pytest.raises(EvidenceUnavailable):
        OpenSSLSigner(Path("/other.pem"))(b"synthetic", timeout=1)


class FakeResponse:
    code = 200

    def __init__(self, body=b"ok", headers=None):
        self.body = body
        self.headers = headers or {}
        self.bounds = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit):
        self.bounds.append(limit)
        return self.body[:limit]


@pytest.mark.parametrize(
    "body,headers,complete",
    [
        (b"ok", {}, True),
        (b"ok", {"Content-Length": "2"}, True),
        (b"ok", {"Content-Length": "3"}, False),
        (b"ok", {"Content-Length": "bad"}, False),
        (b"toolong", {}, False),
        (b"ok", {"Content-Encoding": "gzip"}, False),
    ],
)
def test_worker_bounded_body_and_completeness(monkeypatch, body, headers, complete):
    from commander.infrastructure.ci_handoff import transport

    reply = FakeResponse(body, headers)

    class Opener:
        def open(self, request, timeout):
            assert timeout == 1
            return reply

    monkeypatch.setattr(transport.urllib.request, "build_opener", lambda *a: Opener())
    parent, child = socket.socketpair()
    _https_worker(child, GITHUB + "/synthetic", {}, None, 1, 3)
    raw = json.loads(parent.recv(4096))
    parent.close()
    assert raw[2] is complete
    assert reply.bounds == [4]


def hanging_worker(channel, *args):
    try:
        time.sleep(30)
    finally:
        channel.close()


def complete_worker(channel, *args):
    channel.sendall(json.dumps([200, b"offline".hex(), True, None]).encode())
    channel.close()


@pytest.mark.parametrize("worker", [hanging_worker, complete_worker])
def test_parent_enforces_deadline_without_network(monkeypatch, worker):
    from commander.infrastructure.ci_handoff import transport

    fork = multiprocessing.get_context("fork")
    monkeypatch.setattr(transport.multiprocessing, "get_context", lambda _: fork)
    monkeypatch.setattr(transport, "_https_worker", worker)
    start = time.monotonic()
    if worker is hanging_worker:
        with pytest.raises(TransientReadError):
            HttpsExchange()(
                GITHUB + "/synthetic",
                headers={},
                data=None,
                timeout=0.15,
                max_bytes=100,
            )
    else:
        assert (
            HttpsExchange()(
                GITHUB + "/synthetic", headers={}, data=None, timeout=1, max_bytes=100
            ).body
            == b"offline"
        )
    assert time.monotonic() - start < 2
    assert not multiprocessing.active_children()


def test_jwt_claims_and_signer_deadline():
    import base64

    calls = []

    def signer(message, *, timeout):
        calls.append((message, timeout))
        return b"s" * 256

    authenticate_github(
        CONFIG,
        timeout=2,
        exchange=Wire(auth_replies()),
        signer=signer,
        clock=lambda: 0,
        wall_clock=lambda: NOW,
    )
    header, claims = calls[0][0].split(b".")
    assert json.loads(base64.urlsafe_b64decode(header + b"=" * (-len(header) % 4))) == {
        "alg": "RS256",
        "typ": "JWT",
    }
    assert json.loads(base64.urlsafe_b64decode(claims + b"=" * (-len(claims) % 4))) == {
        "iat": NOW - 60,
        "exp": NOW + 540,
        "iss": "101",
    }
    assert calls[0][1] == 2

    def broken(*args, **kwargs):
        raise OSError(TOKEN)

    with pytest.raises(EvidenceUnavailable) as caught:
        authenticate_github(CONFIG, timeout=1, exchange=Wire([]), signer=broken)
    assert TOKEN not in str(caught.value)
    now = [0]

    def late(*args, **kwargs):
        now[0] = 2
        return b"s" * 256

    wire = Wire([])
    with pytest.raises(TransientReadError):
        authenticate_github(
            CONFIG, timeout=1, exchange=wire, signer=late, clock=lambda: now[0]
        )
    assert not wire.calls


@pytest.mark.parametrize("limit", [0, -1, True, 8 * 1024 * 1024 + 1])
def test_invalid_body_bounds(limit):
    wire = Wire([])
    for client in (
        GitHubReadClient(github(), exchange=wire),
        NotionReadClient(notion(), page=PAGE, exchange=wire),
    ):
        with pytest.raises(EvidenceUnavailable):
            client.read(ROOT + "/pulls/1", timeout=1, max_bytes=limit)
    assert not wire.calls


def test_backward_clock_and_redirect_exhaustion():
    values = iter([2, 1])
    with pytest.raises(EvidenceUnavailable):
        GitHubReadClient(github(), exchange=Wire([]), clock=lambda: next(values)).read(
            ROOT + "/pulls/1", timeout=1, max_bytes=100
        )
    now = [0]
    wire = Wire([])

    def late_redirect(*args, **kwargs):
        now[0] = 1
        wire.calls.append((args, kwargs))
        return HttpReply(302, b"", location="https://logs.example.test/log")

    with pytest.raises(TransientReadError):
        GitHubReadClient(
            github(),
            exchange=late_redirect,
            trusted_log_hosts=frozenset({"logs.example.test"}),
            clock=lambda: now[0],
        ).read(ROOT + "/actions/jobs/1/logs", timeout=1, max_bytes=100)
    assert len(wire.calls) == 1


def test_parent_spawn_ipc_without_network(monkeypatch):
    from commander.infrastructure.ci_handoff import transport

    context = multiprocessing.get_context("spawn")

    class OfflineContext:
        def Process(self, *, target, args, daemon):
            return context.Process(target=complete_worker, args=args, daemon=daemon)

    monkeypatch.setattr(
        transport.multiprocessing, "get_context", lambda _: OfflineContext()
    )
    assert (
        HttpsExchange()(
            GITHUB + "/synthetic", headers={}, data=None, timeout=2, max_bytes=100
        ).body
        == b"offline"
    )
    assert not multiprocessing.active_children()


def malformed_worker(channel, *args):
    channel.sendall(b"malformed-response")
    channel.close()


def oversized_worker(channel, *args):
    try:
        channel.sendall(b"x" * 20000)
    finally:
        channel.close()


@pytest.mark.parametrize(
    "worker,error",
    [(malformed_worker, TransientReadError), (oversized_worker, EvidenceUnavailable)],
)
def test_parent_rejects_malformed_or_oversized_ipc(monkeypatch, worker, error):
    from commander.infrastructure.ci_handoff import transport

    fork = multiprocessing.get_context("fork")
    monkeypatch.setattr(transport.multiprocessing, "get_context", lambda _: fork)
    monkeypatch.setattr(transport, "_https_worker", worker)
    with pytest.raises(error):
        HttpsExchange()(
            GITHUB + "/synthetic", headers={}, data=None, timeout=1, max_bytes=1
        )
    assert not multiprocessing.active_children()


def test_worker_skips_provider_error_bodies_and_never_redirects(monkeypatch):
    from email.message import Message

    from commander.infrastructure.ci_handoff import transport

    headers = Message()
    headers["Content-Length"] = "9000"
    headers["Location"] = "https://logs.example.test/synthetic"
    calls = []

    class Opener:
        def open(self, request, timeout):
            calls.append(request)
            raise transport.urllib.error.HTTPError(
                request.full_url, 302, "synthetic", headers, None
            )

    handlers = []

    def build(*args):
        handlers.extend(args)
        return Opener()

    monkeypatch.setattr(transport.urllib.request, "build_opener", build)
    parent, child = socket.socketpair()
    _https_worker(child, GITHUB + "/synthetic", {}, None, 1, 3)
    raw = json.loads(parent.recv(4096))
    parent.close()
    assert raw == [302, "", True, "https://logs.example.test/synthetic"]
    assert len(calls) == 1
    assert handlers[0].proxies == {}
    assert (
        handlers[1].redirect_request(
            None, None, 302, None, None, "https://unknown.test"
        )
        is None
    )


def effect_github(wire=None):
    from commander.infrastructure.ci_handoff.identity import (
        EFFECT_PERMISSIONS,
        PermissionProfile,
    )

    replies = auth_replies()
    for index in (1, 2):
        raw = json.loads(replies[index].body)
        raw["permissions"] = EFFECT_PERMISSIONS
        replies[index] = response(raw, replies[index].status)
    return authenticate_github(
        CONFIG,
        timeout=15,
        profile=PermissionProfile.EFFECT,
        exchange=wire or Wire(replies),
        signer=lambda *a, **k: b"s" * 256,
        clock=lambda: 0,
        wall_clock=lambda: NOW,
    )


def test_explicit_effect_profile_requests_smallest_scoped_grants():
    from commander.infrastructure.ci_handoff.identity import (
        EFFECT_PERMISSIONS,
        PermissionProfile,
    )

    replies = auth_replies()
    for index in (1, 2):
        raw = json.loads(replies[index].body)
        raw["permissions"] = EFFECT_PERMISSIONS
        replies[index] = response(raw, replies[index].status)
    wire = Wire(replies)
    identity = effect_github(wire)
    assert (
        identity.profile is PermissionProfile.EFFECT
        and identity.bot_id == CONFIG.bot_id
    )
    assert json.loads(wire.calls[2][1]["data"]) == {
        "repository_ids": [CONFIG.repository_id],
        "permissions": EFFECT_PERMISSIONS,
    }
    assert EFFECT_PERMISSIONS == {**PERMISSIONS, "pull_requests": "write"}
    assert (
        EFFECT_PERMISSIONS["contents"] == "read" and "issues" not in EFFECT_PERMISSIONS
    )
    assert github().profile is PermissionProfile.READ


@pytest.mark.parametrize("index", [1, 2])
@pytest.mark.parametrize(
    "patch",
    [
        {"pull_requests": "read"},
        {"contents": "write"},
        {"issues": "write"},
    ],
)
def test_effect_profile_rejects_missing_or_broader_actual_grants(index, patch):
    from commander.infrastructure.ci_handoff.identity import EFFECT_PERMISSIONS

    replies = auth_replies()
    for position in (1, 2):
        raw = json.loads(replies[position].body)
        raw["permissions"] = {
            **EFFECT_PERMISSIONS,
            **(patch if position == index else {}),
        }
        replies[position] = response(raw, replies[position].status)
    wire = Wire(replies)
    with pytest.raises(EvidenceUnavailable):
        effect_github(wire)
    assert len(wire.calls) == index + 1


def test_effect_clients_reject_default_read_identity_without_wire():
    from commander.infrastructure.ci_handoff.transport import (
        GitHubEffectClient,
        NotionEffectClient,
    )

    wire = Wire([])
    with pytest.raises(EvidenceUnavailable):
        GitHubEffectClient(github(), exchange=wire)
    with pytest.raises(EvidenceUnavailable):
        NotionEffectClient(notion(), page=PAGE, exchange=wire)
    assert not wire.calls


def test_notion_effect_identity_pins_single_page():
    from commander.infrastructure.ci_handoff.transport import NotionEffectClient

    identity = authenticate_notion(
        TOKEN,
        expected_bot_id=BOT,
        timeout=1,
        effect_page=PAGE,
        exchange=Wire([response({"id": BOT, "type": "bot", "name": "AW Automation"})]),
    )
    assert identity.effect_page == PAGE
    with pytest.raises(EvidenceUnavailable):
        NotionEffectClient(identity, page=BLOCK, exchange=Wire([]))
    with pytest.raises(EvidenceUnavailable):
        authenticate_notion(
            TOKEN,
            expected_bot_id=BOT,
            timeout=1,
            effect_page="../bad",
            exchange=Wire([]),
        )


@pytest.mark.parametrize("status", [302, 401, 403, 429, 500])
def test_native_ready_denial_or_ambiguity_never_retries(status):
    from commander.infrastructure.ci_handoff.transport import (
        Deadline,
        GitHubEffectClient,
    )

    wire = Wire([HttpReply(status, TOKEN.encode(), location="https://evil.example")])
    client = GitHubEffectClient(effect_github(), exchange=wire)
    with pytest.raises(EvidenceUnavailable) as caught:
        client.ready("PR_synthetic", Deadline(1))
    assert TOKEN not in str(caught.value) and len(wire.calls) == 1
    assert wire.calls[0][0] == GITHUB + "/graphql"
    assert json.loads(wire.calls[0][1]["data"])["variables"] == {"id": "PR_synthetic"}


def test_effect_route_inputs_fail_before_wire():
    from commander.infrastructure.ci_handoff.transport import (
        Deadline,
        GitHubEffectClient,
        NotionEffectClient,
    )

    wire = Wire([])
    gh = GitHubEffectClient(effect_github(), exchange=wire)
    ni = NotionEffectClient(
        replace(notion(), effect_page=PAGE), page=PAGE, exchange=wire
    )
    calls = [
        lambda: gh.ready("query{viewer{id}}", Deadline(1)),
        lambda: gh.comment(True, "body", Deadline(1)),
        lambda: gh.comments(7, 11, Deadline(1)),
        lambda: ni.status("Scope", "Approved", Deadline(1)),
        lambda: ni.comments("bad-cursor", Deadline(1)),
        lambda: ni.comment("x" * 2001, Deadline(1)),
    ]
    for call in calls:
        with pytest.raises(EvidenceUnavailable):
            call()
    assert not wire.calls


def test_status_patch_worker_uses_native_method_and_json_headers(monkeypatch):
    from commander.infrastructure.ci_handoff import transport

    calls = []

    class Opener:
        def open(self, request, timeout):
            calls.append(request)
            return FakeResponse(b"{}")

    monkeypatch.setattr(transport.urllib.request, "build_opener", lambda *a: Opener())
    parent, child = socket.socketpair()
    _https_worker(
        child,
        NOTION + "/v1/pages/" + PAGE,
        {"Content-Type": "application/json"},
        b"{}",
        1,
        100,
        "PATCH",
    )
    json.loads(parent.recv(4096))
    parent.close()
    assert calls[0].get_method() == "PATCH"
    assert calls[0].get_header("Content-type") == "application/json"
