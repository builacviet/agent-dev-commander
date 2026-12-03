"""PERF-05 Automation adapter and serialized, restartable CI handoff.

Live activation deliberately remains unavailable in this increment. Tests inject
an offline API; neither Coder nor TL credentials are used by this module.
"""

from __future__ import annotations

import argparse
import base64
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Protocol

try:
    from . import codex_dispatch as dispatch
    from .ci_handoff import (
        WORKFLOWS,
        Assignment,
        Candidate,
        Decision,
        JobEvidence,
        Publication,
        Reconcile,
        RunEvidence,
        Verdict,
        candidate_from_dispatch,
        evaluate_ci,
    )
except ImportError:  # Installed scripts and direct CLI execution.
    import codex_dispatch as dispatch
    from ci_handoff import (
        WORKFLOWS,
        Assignment,
        Candidate,
        Decision,
        JobEvidence,
        Publication,
        Reconcile,
        RunEvidence,
        Verdict,
        candidate_from_dispatch,
        evaluate_ci,
    )

# Requires separately approved governance sync, deployment and live pilot.
# There is intentionally no environment variable or CLI switch to override it.
LIVE_ACTIVATION = False
PERMISSIONS = {
    "contents": "read",
    "actions": "read",
    "checks": "read",
    "pull_requests": "read",
    "issues": "write",
    "metadata": "read",
}
BOT = "builacviet-wfc-automation[bot]"
PEM = Path("/run/secrets/github-automation-app.pem")


class Api(Protocol):
    github_bot_id: int
    notion_bot_id: str

    def request(self, service: str, method: str, path: str, body=None): ...

    def job_log(self, repository: str, job_id: int) -> str: ...


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Automation:
    """Dedicated identity only; sanitized failures, no implicit network retries."""

    def __init__(self, repository: str):
        if not LIVE_ACTIVATION:
            raise Reconcile("Live Automation disabled pending separate approval")
        if repository not in WORKFLOWS:
            raise Reconcile("Unsupported repository")
        self.repository = repository
        self.deadline = time.monotonic() + 45
        self.http = urllib.request.build_opener(NoRedirect())
        try:
            app_id = int(os.environ["GITHUB_AUTOMATION_APP_ID"])
            installation = int(os.environ["GITHUB_AUTOMATION_INSTALLATION_ID"])
            self.github_bot_id = int(os.environ["GITHUB_AUTOMATION_EXPECTED_BOT_ID"])
            self.notion_bot_id = os.environ["NOTION_AUTOMATION_EXPECTED_BOT_ID"]
            self.notion_token = os.environ["NOTION_AUTOMATION_TOKEN"]
            if (
                Path(os.environ["GITHUB_AUTOMATION_PEM_PATH"]) != PEM
                or PEM.resolve(strict=True) != PEM
                or not PEM.is_file()
                or min(app_id, installation, self.github_bot_id) <= 0
                or not self.notion_token
            ):
                raise ValueError
        except (KeyError, ValueError, OSError):
            raise Reconcile(
                "Missing or invalid Automation identity configuration"
            ) from None
        encode = lambda data: base64.urlsafe_b64encode(data).rstrip(b"=").decode()
        clock = int(time.time())
        message = (
            encode(b'{"alg":"RS256","typ":"JWT"}')
            + "."
            + encode(
                json.dumps(
                    {"iat": clock - 60, "exp": clock + 540, "iss": str(app_id)}
                ).encode()
            )
        )
        try:
            signature = subprocess.run(
                ["openssl", "dgst", "-sha256", "-sign", str(PEM)],
                input=message.encode(),
                capture_output=True,
                check=True,
                timeout=10,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            raise Reconcile("Automation signing failed") from None
        jwt = message + "." + encode(signature)
        app = self._json("github", "GET", "/app", jwt)
        installed = self._json(
            "github", "GET", f"/repos/{repository}/installation", jwt
        )
        if (
            app.get("id") != app_id
            or app.get("slug") != BOT.removesuffix("[bot]")
            or installed.get("id") != installation
            or installed.get("app_id") != app_id
            or installed.get("repository_selection") != "selected"
            or installed.get("account", {}).get("login") != "builacviet"
            or installed.get("suspended_at") is not None
            or installed.get("permissions") != PERMISSIONS
        ):
            raise Reconcile("Automation App identity or least permissions mismatch")
        token = self._json(
            "github",
            "POST",
            f"/app/installations/{installation}/access_tokens",
            jwt,
            {"repositories": [repository.split("/")[1]], "permissions": PERMISSIONS},
        )
        if (
            token.get("permissions") != PERMISSIONS
            or [r.get("full_name") for r in token.get("repositories", [])]
            != [repository]
            or not isinstance(token.get("token"), str)
            or not token["token"]
        ):
            raise Reconcile("Automation token scope mismatch")
        self.github_token = token["token"]
        bot = self.request("github", "GET", "/users/" + BOT)
        notion = self.request("notion", "GET", "/users/me")
        if (
            bot.get("id") != self.github_bot_id
            or bot.get("login") != BOT
            or bot.get("type") != "Bot"
            or notion.get("type") != "bot"
            or notion.get("id") != self.notion_bot_id
            or notion.get("name") != "AW Automation"
        ):
            raise Reconcile("Dedicated Automation bot identity mismatch")

    def timeout(self) -> float:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise Reconcile("Bounded handoff observation expired")
        return min(20, remaining)

    def _json(
        self, service: str, method: str, path: str, token: str, body: dict | None = None
    ) -> dict | list:
        root = (
            "https://api.github.com"
            if service == "github"
            else "https://api.notion.com/v1"
        )
        headers = {
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "User-Agent": "commander-ci-handoff",
            "Accept": "application/vnd.github+json"
            if service == "github"
            else "application/json",
        }
        if service == "notion":
            headers["Notion-Version"] = "2022-06-28"
        else:
            headers["X-GitHub-Api-Version"] = "2022-11-28"
        req = urllib.request.Request(
            root + path,
            headers=headers,
            method=method,
            data=None if body is None else json.dumps(body).encode(),
        )
        try:
            with self.http.open(req, timeout=self.timeout()) as response:
                data = response.read(10_000_001)
                if len(data) > 10_000_000:
                    raise Reconcile("API evidence exceeds bounded read")
                return json.loads(data)
        except (OSError, ValueError):
            # Never leak bodies, signed URLs, headers or credentials.
            raise Reconcile(
                "Automation API failed; reconcile before further effects"
            ) from None

    def request(
        self, service: str, method: str, path: str, body: dict | None = None
    ) -> dict | list:
        if (
            service not in ("github", "notion")
            or not path.startswith("/")
            or path.startswith("//")
        ):
            raise Reconcile("Invalid API destination")
        if method != "GET":
            if not LIVE_ACTIVATION:
                raise Reconcile("Live Automation writes disabled")
            permitted = (
                (
                    service == "github"
                    and method == "POST"
                    and re.fullmatch(
                        rf"/repos/{re.escape(self.repository)}/issues/[1-9][0-9]*/comments",
                        path,
                    )
                    and set(body) == {"body"}
                )
                or (
                    service == "notion"
                    and method == "POST"
                    and path == "/comments"
                    and set(body) == {"parent", "rich_text"}
                )
                or (
                    service == "notion"
                    and method == "PATCH"
                    and re.fullmatch(r"/pages/[0-9a-f]{32}", path)
                    and set(body) == {"properties"}
                    and set(body["properties"]) == {"Status"}
                    and body["properties"]["Status"]
                    in (
                        {"status": {"name": "Review"}},
                        {"status": {"name": "Blocked"}},
                    )
                )
            )
            if not permitted:
                raise Reconcile("Automation effect outside endpoint allowlist")
        token = self.github_token if service == "github" else self.notion_token
        return self._json(service, method, path, token, body)

    def job_log(self, repository: str, job_id: int) -> str:
        if repository != self.repository or type(job_id) is not int or job_id <= 0:
            raise Reconcile("Invalid job provenance request")
        req = urllib.request.Request(
            f"https://api.github.com/repos/{repository}/actions/jobs/{job_id}/logs",
            headers={"Authorization": "Bearer " + self.github_token},
        )
        try:
            try:
                response = self.http.open(req, timeout=self.timeout())
            except urllib.error.HTTPError as exc:
                if exc.code != 302:
                    raise Reconcile("Job log unavailable") from None
                target = exc.headers.get("Location", "")
                parsed = urllib.parse.urlsplit(target)
                if (
                    parsed.scheme != "https"
                    or parsed.username
                    or parsed.password
                    or parsed.port not in (None, 443)
                    or not (parsed.hostname or "").endswith(
                        (".blob.core.windows.net", ".actions.githubusercontent.com")
                    )
                ):
                    raise Reconcile("Untrusted job log redirect") from None
                # Signed log URL gets no Authorization header and no redirects.
                response = self.http.open(
                    urllib.request.Request(target), timeout=self.timeout()
                )
            with response:
                data = response.read(10_000_001)
                if len(data) > 10_000_000:
                    raise Reconcile("Job log exceeds bounded read")
                return data.decode("utf-8")
        except (OSError, ValueError):
            raise Reconcile("Job log unavailable; tested SHA not established") from None


def pages(api: Api, service: str, path: str, key: str | None = None) -> list:
    """Bounded complete pagination; never silently treat truncated data as proof."""
    rows = []
    cursor = None
    for page in range(1, 11):
        join = "&" if "?" in path else "?"
        query = (
            "per_page=100&page=" + str(page)
            if service == "github"
            else "page_size=100"
            + ("&start_cursor=" + urllib.parse.quote(cursor) if cursor else "")
        )
        data = api.request(service, "GET", path + join + query)
        batch = data[key] if key else data
        if not isinstance(batch, list):
            raise Reconcile("Invalid evidence page")
        rows.extend(batch)
        if service == "github" and len(batch) < 100:
            return rows
        if service == "notion":
            if data.get("has_more") is False:
                return rows
            cursor = data.get("next_cursor")
            if not isinstance(cursor, str) or not cursor:
                raise Reconcile("Incomplete Notion evidence")
    raise Reconcile("Evidence pagination limit reached")


def tested_checkout(log: str, sha: str, pr_number: int | None) -> str | None:
    """Read checkout action output, not the workflow-run head_sha or green badge.

    Raw runner log timestamps distinguish output lines from embedded shell text.
    A PR must additionally checkout its exact merge ref. Multiple checkouts or
    conflicting SHA output are ambiguous. Missing logs fail closed.
    """
    lines = [re.sub(r"^\d{4}-\d\d-\d\dT\S+Z ", "", line) for line in log.splitlines()]
    commits = [
        lines[i + 1]
        for i, line in enumerate(lines[:-1])
        if re.fullmatch(r"\[command\]/\S+/git log -1 --format=%H", line)
    ]
    checkouts = [
        line for line in lines if re.fullmatch(r"\[command\]/\S+/git checkout .+", line)
    ]
    if commits != [sha] or len(checkouts) != 1:
        return None
    if pr_number is not None and not checkouts[0].endswith(
        f" refs/remotes/pull/{pr_number}/merge"
    ):
        return None
    explicit = [
        line.removeprefix("Tested SHA: ")
        for line in lines
        if line.startswith("Tested SHA: ")
    ]
    if explicit and set(explicit) != {sha}:
        return None
    return sha


def contract_digest(blocks: list) -> str:
    # Pin the full approved task text, including amendments, with block identities.
    payload = [
        (b["id"], b["type"], b.get(b["type"], {}).get("rich_text", [])) for b in blocks
    ]
    if any(b.get("has_children") for b in blocks):
        raise Reconcile("Nested task contracts require independent reconciliation")
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def notion_eligible(api: Api, authority: dict, allowed_statuses: set[str]) -> str:
    page = authority["notion_page"]
    task = api.request("notion", "GET", f"/pages/{page}")
    props = task.get("properties", {})
    task_id = "".join(
        x.get("plain_text", "") for x in props.get("Task ID", {}).get("rich_text", [])
    )
    status = (props.get("Status", {}).get("status") or {}).get("name")
    if (
        task.get("id", "").replace("-", "") != page
        or task.get("archived")
        or task_id != authority["task"]
        or (props.get("Owner Gate", {}).get("select") or {}).get("name") != "Approved"
        or status not in allowed_statuses
    ):
        raise Reconcile("Current Notion task is not eligible")
    blocks = pages(api, "notion", f"/blocks/{page}/children", "results")
    if contract_digest(blocks) != authority["notion_contract_sha256"]:
        raise Reconcile("Notion execution contract changed")
    return status


def publication(api: Api, candidate: Candidate, number: int) -> Publication:
    a = candidate.assignment
    root = f"/repos/{a.repository}"
    pr = api.request("github", "GET", root + f"/pulls/{number}")
    files = pages(api, "github", root + f"/pulls/{number}/files")
    compare = api.request(
        "github", "GET", root + f"/compare/{a.base}...{candidate.head}"
    )
    # GitHub compare caps files at 300; equality at the cap is not complete proof.
    approved_files = compare.get("files", [])
    if (
        compare.get("status") not in ("ahead", "identical")
        or len(approved_files) >= 300
    ):
        raise Reconcile("Approved-base ancestry or complete diff unavailable")
    # Machine-readable Coder declarations in the PR description; never agent final text.
    matches = re.findall(
        r"<!-- commander-local-evidence\n(.*?)\n-->", pr.get("body") or "", re.DOTALL
    )
    if len(matches) != 1:
        raise Reconcile("Missing unique Coder local evidence in Draft PR")
    try:
        evidence = json.loads(matches[0])
    except ValueError:
        raise Reconcile("Invalid Coder local evidence") from None
    changed = lambda rows: tuple(
        p for row in rows for p in (row.get("previous_filename"), row["filename"]) if p
    )
    return Publication(
        number=pr["number"],
        repository=pr["base"]["repo"]["full_name"],
        creator_id=pr["user"]["id"],
        head_repository=pr["head"]["repo"]["full_name"],
        branch=pr["head"]["ref"],
        base_branch=pr["base"]["ref"],
        base_sha=pr["base"]["sha"],
        head=pr["head"]["sha"],
        merge_sha=pr.get("merge_commit_sha"),
        state=pr["state"],
        draft=pr["draft"],
        changed_paths=changed(files),
        approved_changed_paths=changed(approved_files),
        diff_complete=len(files) == pr.get("changed_files"),
        task=evidence.get("task"),
        notion_page=evidence.get("notion_page"),
        tested_head=evidence.get("tested_head"),
        handoff_status=evidence.get("handoff_status"),
        local_verification=evidence.get("local_verification"),
        self_review_recorded=evidence.get("self_review_recorded"),
        blockers=tuple(evidence.get("blockers", ["missing"])),
    )


def ci_runs(api: Api, candidate: Candidate, pr: Publication) -> tuple[RunEvidence, ...]:
    a = candidate.assignment
    root = f"/repos/{a.repository}"
    rows = pages(
        api,
        "github",
        root + f"/actions/runs?head_sha={candidate.head}",
        "workflow_runs",
    )
    path, required = WORKFLOWS[a.repository]
    # Only load the newest run/attempt for each event; old logs may be expired.
    selected = []
    for event in ("push", "pull_request"):
        eligible = [
            r
            for r in rows
            if r.get("event") == event
            and r.get("path") == path
            and r.get("head_sha") == candidate.head
            and r.get("head_branch") == a.branch
        ]
        if not eligible:
            continue
        latest = max((r["run_number"], r["run_attempt"]) for r in eligible)
        newest = [r for r in eligible if (r["run_number"], r["run_attempt"]) == latest]
        if len(newest) != 1:
            raise Reconcile("Ambiguous workflow provenance")
        row = newest[0]
        if row.get("repository", {}).get("full_name") != a.repository:
            raise Reconcile("Workflow repository mismatch")
        jobs = pages(
            api,
            "github",
            root + f"/actions/runs/{row['id']}/attempts/{row['run_attempt']}/jobs",
            "jobs",
        )
        expected = candidate.head if event == "push" else pr.merge_sha
        association = None
        if event == "pull_request" and expected:
            commit = api.request("github", "GET", root + f"/git/commits/{expected}")
            if commit.get("sha") != expected or [
                p.get("sha") for p in commit.get("parents", [])
            ] != [pr.base_sha, candidate.head]:
                raise Reconcile("Current merge-ref parents are not established")
        evidence = []
        for job in jobs:
            if job["name"] not in required:
                continue
            if (
                job.get("run_id") != row["id"]
                or job.get("run_attempt") != row["run_attempt"]
            ):
                raise Reconcile("Job run/attempt mismatch")
            sha = None
            if job["status"] == "completed" and expected:
                sha = tested_checkout(
                    api.job_log(a.repository, job["id"]),
                    expected,
                    pr.number if event == "pull_request" else None,
                )
            evidence.append(
                JobEvidence(job["name"], job["status"], job.get("conclusion"), sha)
            )
        if (
            event == "pull_request"
            and evidence
            and all(j.tested_sha == expected for j in evidence)
        ):
            association = pr.number
        selected.append(
            RunEvidence(
                a.repository,
                path,
                event,
                a.branch,
                candidate.head,
                row["run_number"],
                row["run_attempt"],
                row["id"],
                row["status"],
                row.get("conclusion"),
                association,
                tuple(sorted(evidence, key=lambda job: job.name)),
                True,
            )
        )
    return tuple(selected)


def rich_text(text: str) -> list:
    return [{"type": "text", "text": {"content": text}}]


def text_of(row: dict, service: str) -> str:
    if service == "github":
        return row.get("body", "")
    return "".join(
        x.get("plain_text", x.get("text", {}).get("content", ""))
        for x in row.get("rich_text", [])
    )


def reconcile_effects(
    api: Api,
    authority: dict,
    candidate: Candidate,
    decision: Decision,
    journal: Path,
    recheck: Callable[[set[str]], str],
) -> str:
    """Journal intent before effects; ambiguous creates are read-reconcile only.

    All calls execute under registry+task locks. Fresh authorization and full
    evidence are rechecked before every write. Remote systems lack a shared
    transaction: remaining check/write races require a separately approved pilot.
    """
    if decision.verdict is Verdict.PENDING:
        return Verdict.PENDING.value
    target = "Review" if decision.verdict is Verdict.PASS else "Blocked"
    event = "READY_FOR_TL_REVIEW" if decision.verdict is Verdict.PASS else "CI_FAILED"
    repo, head, number = authority["repository"], candidate.head, authority["pr_number"]
    identity = json.dumps(
        [authority["task"], repo, number, head, [asdict(r) for r in decision.runs]],
        sort_keys=True,
    )
    digest = hashlib.sha256(identity.encode()).hexdigest()
    marker = f"commander-ci-handoff:{digest}"
    record = (
        dispatch.read_json(journal)
        if journal.exists()
        else {"evidence": digest, "effects": {}}
    )
    if record.get("evidence") != digest:
        raise Reconcile(
            "Evidence changed after prior handoff; independent reconciliation required"
        )
    effects = record["effects"]
    allowed = {"In Progress"}
    if effects.get("status") in ("intent", "done"):
        allowed.add(target)
    links = [
        f"https://github.com/{repo}/actions/runs/{r.run_id}/attempts/{r.attempt}"
        for r in decision.runs
    ]
    details = "\n".join(
        f"{r.event}: {j.name}: {j.conclusion}; tested {j.tested_sha}"
        for r in decision.runs
        for j in r.jobs
    )
    pr_url = f"https://github.com/{repo}/pull/{number}"
    github_body = (
        f"{event} {authority['task']} {pr_url} HEAD {head}\nCI {decision.verdict.value}\n{details}\n"
        + "\n".join(links)
        + f"\n<!-- {marker} -->"
    )
    notion_body = (
        f"{event} {authority['task']} {pr_url} HEAD {head}\n"
        + "\n".join(links)
        + f"\n{marker}"
    )
    if len(notion_body) > 2000 or len(github_body) > 65536:
        raise Reconcile("Handoff exceeds comment limits")
    for service, name, body in (
        ("github", "github", github_body),
        ("notion", "notion", notion_body),
    ):
        recheck(allowed)
        path = (
            f"/repos/{repo}/issues/{number}/comments"
            if service == "github"
            else "/comments"
        )
        read_path = (
            path
            if service == "github"
            else f"/comments?block_id={authority['notion_page']}"
        )
        rows = pages(
            api, service, read_path, None if service == "github" else "results"
        )
        matches = [r for r in rows if marker in text_of(r, service)]
        bot_id = api.github_bot_id if service == "github" else api.notion_bot_id
        author = lambda row, service=service: row.get(
            "user" if service == "github" else "created_by", {}
        ).get("id")

        def associated(row, service=service):
            if service == "github":
                return (
                    row.get("issue_url")
                    == f"https://api.github.com/repos/{repo}/issues/{number}"
                    and row.get("html_url") == f"{pr_url}#issuecomment-{row.get('id')}"
                )
            return (
                row.get("parent", {}).get("page_id", "").replace("-", "")
                == authority["notion_page"]
            )

        if matches:
            if (
                len(matches) != 1
                or text_of(matches[0], service) != body
                or author(matches[0]) != bot_id
                or not associated(matches[0])
            ):
                raise Reconcile("Conflicting handoff notice")
        else:
            if name in effects:
                raise Reconcile("Uncertain or missing prior comment; never replay POST")
            effects[name] = "intent"
            dispatch.atomic(journal, record)
            recheck(allowed)
            payload = (
                {"body": body}
                if service == "github"
                else {
                    "parent": {"page_id": authority["notion_page"]},
                    "rich_text": rich_text(body),
                }
            )
            created = api.request(service, "POST", path, payload)
            if (
                author(created) != bot_id
                or text_of(created, service) != body
                or not created.get("id")
                or not associated(created)
            ):
                raise Reconcile("Unverified comment create; reconcile only")
        effects[name] = "done"
        dispatch.atomic(journal, record)
    current = recheck(allowed)
    if current != target:
        if "status" in effects:
            raise Reconcile("Uncertain or externally changed status; reconcile only")
        effects["status"] = "intent"
        dispatch.atomic(journal, record)
        allowed.add(target)
        recheck({"In Progress"})
        api.request(
            "notion",
            "PATCH",
            f"/pages/{authority['notion_page']}",
            {"properties": {"Status": {"status": {"name": target}}}},
        )
        if recheck(allowed) != target:
            raise Reconcile("Notion Status update not established")
    effects["status"] = "done"
    dispatch.atomic(journal, record)
    return event


def run_authorized(authority: dict, run: Path, api: Api | None = None) -> str:
    """One bounded observation per explicit invocation/reconcile; no waiting loop."""
    if api is None and not LIVE_ACTIVATION:
        raise Reconcile("Live Automation disabled pending governance sync and pilot")
    required = (
        "task",
        "repository",
        "approved_base",
        "launch_base",
        "branch",
        "invocation",
        "notion_page",
        "allowed_paths",
        "notion_contract_sha256",
        "pr_number",
        "worktree",
    )
    if authority.get("approved") is not True or any(
        k not in authority for k in required
    ):
        raise Reconcile("Incomplete explicit CI handoff authorization")
    if type(authority["pr_number"]) is not int or authority["pr_number"] <= 0:
        raise Reconcile("Invalid authorized PR")
    a = Assignment(
        authority["task"],
        authority["repository"],
        authority["approved_base"],
        authority["branch"],
        authority["invocation"],
        authority["notion_page"],
        frozenset(authority["allowed_paths"]),
        authority["launch_base"],
    )
    root = Path.home() / ".local" / "state" / "commander-dispatch"
    if run.parent.parent != root or any(
        path.is_symlink()
        or path.stat().st_uid != os.getuid()
        or path.stat().st_mode & 0o077
        for path in (root, run.parent, run)
    ):
        raise Reconcile("Handoff must use the private fixed dispatch registry")
    if (
        run.is_symlink()
        or run.resolve() != run.absolute()
        or run.name != a.invocation
        or run.parent.name != a.task
    ):
        raise Reconcile("Invocation path mismatch")
    with (
        (run.parent.parent / "registry.lock").open("a+") as registry,
        (run.parent / "lock").open("a+") as lock,
    ):
        try:
            fcntl.flock(registry, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Reconcile("Execution or another handoff is active") from None

        def current():
            if max(run.parent.glob("run-*")) != run:
                raise Reconcile("Invocation is no longer latest")
            inspection = dispatch.inspect(run)
            if inspection["metadata"].get("worktree") != authority["worktree"]:
                raise Reconcile("Invocation worktree mismatch")
            candidate = candidate_from_dispatch(a, inspection)
            work = Path(authority["worktree"])
            if (
                dispatch.git(work, "branch", "--show-current") != a.branch
                or dispatch.git(work, "remote", "get-url", "origin")
                != f"https://github.com/{a.repository}.git"
            ):
                raise Reconcile("Current worktree identity mismatch")
            if dispatch.worktree_evidence(work) != {
                "head": candidate.head,
                "dirty": False,
            }:
                raise Reconcile("Current worktree changed")
            return candidate

        candidate = current()
        remote = api or Automation(a.repository)
        pr = publication(remote, candidate, authority["pr_number"])
        decision = evaluate_ci(candidate, pr, ci_runs(remote, candidate, pr))

        def recheck(allowed):
            if current() != candidate:
                raise Reconcile("Candidate changed")
            status = notion_eligible(remote, authority, allowed)
            fresh = publication(remote, candidate, pr.number)
            if (
                fresh != pr
                or evaluate_ci(candidate, fresh, ci_runs(remote, candidate, fresh))
                != decision
            ):
                raise Reconcile("PR or CI evidence changed")
            return status

        if decision.verdict is Verdict.PENDING:
            recheck({"In Progress"})
            return Verdict.PENDING.value
        return reconcile_effects(
            remote, authority, candidate, decision, run / "ci-handoff.json", recheck
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--authorization", required=True)
    parser.add_argument("--run", required=True)
    args = parser.parse_args()
    try:
        print(
            run_authorized(dispatch.read_json(Path(args.authorization)), Path(args.run))
        )
        return 0
    except (Reconcile, dispatch.Refusal, OSError, ValueError, KeyError, TypeError):
        print(
            "CI handoff requires independent reconciliation; live activation remains disabled",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
