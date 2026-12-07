# Commander Remote → Codex CLI dispatch runbook

**Route:** `COMMANDER_REMOTE` only. **Audience:** Tech Lead operating manual DEVELOPMENT through Desktop Commander Remote. This is not the Agent Workflow product's Controller/Worker dispatch, Owner-pasted Codex Desktop prompts, or another direct handoff. Common task authorization, Coder verification, TL review and Owner-only merge still apply; see the [local Team Lead instructions](../roles/team-lead.md). When operating on another repository, follow its approved task and governing repository instructions as well.

## 1. Preflight

- Read the approved Notion task and relevant repository instructions. Confirm task ID, scope, publication grant, approved model/effort, device, repository, exact fetched `origin/main` SHA, dedicated branch/worktree and current Git state. Do not change the shared main checkout.
- Use the configured GitHub Coder skill's supported dedicated task checkout convention: `/workspace/<repository>/.worktrees/<task>` on a `codex/*` branch. For `agent-dev-commander`, use `/workspace/agent-dev-commander/.worktrees/<task>`. Keep logs outside that checkout. Verify the actual resolved path, repository, branch and publication prerequisites against the installed skill before dispatch; a verified identity does not establish Git metadata write access. Use read-only checks, not a trial commit or push. If prerequisites do not match, stop and resolve the approved assignment before implementation. Never rename or relocate an active checkout or weaken the skill's checks. For an existing blocked task, reconcile its stopped session and preserve its diff, index and logs; any worktree relocation requires an approved assignment amendment and revalidation.
- Reconcile existing process/session, branch, worktree, and PR before starting; never run two sessions for the same task concurrently.
- Keep a dedicated task log directory outside the worktree with restricted permissions. Save the approved prompt, events, stderr, final result and exit status; do not expose credentials or unfiltered logs.

## 2. Launch and resume

Use `app/scripts/codex_dispatch.py` from the source repository root as the invocation reference. In the image, run `scripts/codex_dispatch.py` from `/opt/commander-monitor`; both file and `python -m scripts.codex_dispatch` entrypoints remain supported there. It requires Python 3.11+, Linux, Git and exactly Codex CLI 0.174.0. The operator must independently verify the approved task, identity, authorization and network setting before each invocation. An authorization record is evidence supplied by the operator; it is not a grant and the CLI cannot authenticate the record's author. Never use this tool to widen an approval or override a native reviewer denial.

Prepare a private UTF-8 prompt and a private JSON authorization record outside every Git worktree. The record must contain `approved: true`, `operation` (`start` or `resume`), `task`, `repository` (`owner/name`), `base` (full SHA), `branch`, resolved `worktree`, `model`, `effort`, `network` (`"true"` or `"false"`), `reviewer` (`"auto_review"`), and `prompt_sha256` (lowercase SHA-256 of the exact prompt bytes). A resume record must also include the independently verified `session` UUID and `prior_invocation` (the latest run directory name, such as `run-000001`). Each resume authorization is consumed by creating the next run and cannot authorize another resume. Obtain a fresh TL authorization for each resume. Specify the approved model and reasoning effort each time; there are no defaults.

```bash
python app/scripts/codex_dispatch.py start \
  --task "$task" --repository "$repository" --base "$base" \
  --branch "$branch" --worktree "$worktree" --model "$model" \
  --effort "$effort" --network "$network" --prompt "$prompt_file" \
  --authorization "$authorization_file"
python app/scripts/codex_dispatch.py status --task "$task"
python app/scripts/codex_dispatch.py resume \
  --task "$task" --repository "$repository" --base "$base" \
  --branch "$branch" --worktree "$worktree" --model "$model" \
  --effort "$effort" --network "$network" --prompt "$prompt_file" \
  --authorization "$authorization_file" --session "$session_id"
```

The command waits for the child and closes its stdin. Check status separately while it runs. The fixed per-user registry is `~/.local/state/commander-dispatch`; it must be private, outside Git roots and worktrees, and on a local filesystem that supports `flock`. Do not change HOME between invocations or delete, move or edit state to bypass duplicate prevention. Each run retains the prompt, raw events, stderr, final message, invocation metadata, process identity and exit outcome. These files can contain sensitive data; restrict access and never copy raw contents into a handoff. Publication credentials remain subject to their existing trust boundaries.

`RUNNING` requires the matching thread, turn start, progress and live child identity. A stopped process or zero exit is not proof of task completion, publication or CI. Status reports change evidence as unchanged, changed, or unknown using before/after HEAD and worktree cleanliness; a worktree dirty at both points is unknown even if its contents changed. Missing, malformed or interrupted evidence is ambiguous: preserve it and request independent reconciliation; do not retry automatically. Status token totals come only from event usage records. Missing fields remain unknown, reasoning is not added to output, and identical event records make aggregate totals unknown because equal but distinct turns cannot be distinguished from replays without event identities. No quota or cost is inferred.

## 3. Native approval and the verified publication route

The current pin is Codex CLI 0.174.0 in Dockerfile and the dispatch version gate. [PR #24](https://github.com/builacviet/agent-dev-commander/pull/24) merged the version pin and bounded compatibility checks. The closed Draft [pilot PR #27](https://github.com/builacviet/agent-dev-commander/pull/27), merged [PR #28](https://github.com/builacviet/agent-dev-commander/pull/28) and subsequent real task runs provide later DEVELOPMENT execution evidence; a pilot PR need not merge to supply invocation/publication evidence. The earlier version-update document's blanket live-evidence hold is historical; current task launch settings and actual invocation evidence govern each run. Help parsing and fake CLI tests alone prove neither saved-session reviewer inheritance nor native approval outcomes. A successful later task does not establish that every operation, resume or reviewer decision succeeds.

Historical Codex CLI 0.161.0 evidence: the official Auto-review reviewer was exercised in the Owner-approved resume of R2-CLEAN-07C3C6D. The existing GitHub Coder Skill performed identity, commit, ordinary push and one Draft PR; local tests and both hosted CI events passed ([Agent Workflow PR #193](https://github.com/builacviet/agent-workflow/pull/193)). This is evidence of one DEVELOPMENT run, not a current-version guarantee, publication grant or production isolation proof. Commander PR #7 was closed unmerged; reuse the existing Coder skill rather than the experimental publisher.

For a task whose approved execution record explicitly permits native Auto-review, use `approval_policy="on-request"` and `approvals_reviewer="auto_review"` as the preferred per-invocation reviewer settings for both launch and resume. Otherwise retain the authorized reviewer mode; stop if the necessary mode is unavailable or not approved. Preserve the existing sandbox, rules and task scope. In the assignment, tell Coder to request required native approvals, respect the reviewer decision and report a blocker on denial. Do not put reviewer configuration instructions solely in the Coder prompt. Reconcile previous failed or ambiguous effects before resuming. Respect actual reviewer denials; stop rather than switching identities, expanding permissions or retrying a denied operation. Do not confuse Codex execution approval with independent GitHub technical review or Owner merge approval. The approved launch/resume settings and actual outcome belong in task evidence. This document records the verified route; it does not change default configuration or authorize future requests.

For tests using synthetic secret files, check that the disposable pytest temporary directory has no Git root ancestor. If the sandbox prevents the required test setup, use only the approved native permission mechanism or report a blocker; never change the secret guard to make tests pass.

## 4. Verify actual startup

- Process creation or a live PID alone means `STARTING / NOT VERIFIED`, not `RUNNING`.
- Inspect JSON events for `thread.started` with its `thread_id`, `turn.started`, and evidence of actual execution/progress. Check liveness and sanitized initialization errors. For a resumed turn, verify the existing session identity. Record task, session ID, worktree, launch time and log location before declaring `RUNNING`.
- If startup evidence is missing or stderr indicates a stalled invocation, inspect the exact process, session, cwd and Git state. Preserve all evidence and seek independent reconciliation. Do not relaunch or resume automatically; ambiguous failures require a blocker report.

## 5. Reconcile status and handoff

On a status check, inspect the same session/event log, process and exit code, Git status/diff, final response, and PR/CI when applicable. Distinguish `STARTING`, `RUNNING`, `BLOCKED`, `PR_OPENED / CI_PENDING`, and `READY_FOR_TL_REVIEW` by actual evidence. A zero exit code alone does not prove implementation, tests, or publication. Resume the same session after authorized blocker resolution; preserve prior evidence. A Notion MCP OAuth warning is not proof that the separate Coder skill credentials failed; verify the dedicated actor separately without exposing secrets. Do not imply chat is monitoring in the background.

Follow [Coder handoff](../roles/coder.md#finish-and-hand-off) and canonical [CI verification requirements](../conventions/engineering-standards.md#verification). Local verification precedes authorized Draft publication; complete exact HEAD/base/merge provenance gates readiness. Agent Workflow retains its separate policy. Record reviewer mode, actual approval outcome and manual intervention. No new grants or automatic dispatch follow from this runbook.

The merged [post-exit handoff](../architecture.md#conditional-automation-and-manual-fallback) is conditional and disabled by default: the CLI does not inject it. A separately approved launcher must supply trusted opt-in, pinned identities and evidence; no environment flag or PR text activates it. Until live activation is separately approved and verified, complete the manual GitHub Conversation notice and Notion routing. Timeout, interruption or ambiguous effects require durable-state reconciliation; do not restart or auto-resume a task to obtain handoff success.

Incident: R2-CLEAN-07C3C6C, 2026-11-30 — initial process waited on stdin with no thread or source edits; closing stdin yielded actual startup events. [Task record](https://app.notion.com/p/422f92014abd81318ee8d69aa642a5b2).


## 6. Automation preparation and manual fallback

Automation remains disabled in the default CLI. No environment setting, receipt,
operator JSON file or successful Codex exit enables it. The existing injection
seam is `execution_dependencies(post_exit=...)`, assembled with
`authorized_post_exit_dependencies(...)`; it is for a separately verified trusted
launcher. The deferred composition adapter can receive the trusted input factory
after execution; it is not a live launcher. Reuse that engine rather than
launching another Codex session.

A trusted launcher must bind explicit approval to the exact assignment, approved
Notion revision and identities for each invocation. Obtain the resulting HEAD,
session and invocation from protected execution metadata, then recheck the latest
successful terminal event, zero exit, clean HEAD and current publication after
execution locks have been released. A Coder-writable authorization record or
registry cannot establish that trust. Missing or unverified isolation must stop
before Automation authentication, credential reads or provider effects.

The current image runs Dispatcher and Codex as the same `node` UID. It cannot
provide this boundary without an additional approved execution/isolation design.
PERF-05-GOLIVE-01 permits no new privilege, sudo, Docker socket, service or
container. Consequently trusted-launcher activation and its credential/authority
boundary are BLOCKED, not proven by offline tests. Keep dedicated Automation
credentials in the existing Windows host `credentials/` directories. Compose loads the Automation settings from the shared env files and mounts the
Automation PEM read-only. These settings are provisioning only: the mount and
shared UID do not isolate credentials or establish launcher authority. Do not
activate Automation in this configuration.
Never use Coder, TL or Owner credentials as an Automation fallback.

Receipt v1 remains an authenticated declaration, not independent local PASS or
TL acceptance. Exactly one current receipt is required. Well-formed receipts
from earlier invocations of the same task, branch, PR and session may remain in
the Conversation, including their previous HEAD/revision. They cannot substitute
for the current receipt. Current duplicates/conflicts, future invocations,
malformed receipts and mismatched actors/bindings refuse handoff. Each correction
needs fresh invocation authorization and a receipt bound to its current HEAD.
Producer/role/installed-skill synchronization remains pending in a separate
increment; this guide does not amend their governing instructions.

Until the boundary and separately approved pilot are verified, use the current
manual Coder verification, Draft PR, exact HEAD/base/merge CI evidence, GitHub
Conversation notice and Notion routing. Independent TL reviews; Owner alone
merges. On pending, timeout, interruption or partial effects, preserve journals
and reconcile before retry; do not replay uncertain writes. Roll back a future
opt-in by withholding trusted inputs and returning to the default manual path,
without deleting state or restarting a task to bypass authorization. No live
activation or deployment is authorized by this preparation work.
