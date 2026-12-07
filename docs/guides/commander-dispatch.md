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

The merged [post-exit handoff](../architecture.md#conditional-automation-and-manual-fallback) is conditional and disabled by default: the CLI injects it only with explicit operator opt-in. A separately approved launcher must supply trusted opt-in, pinned identities and evidence; no environment flag or PR text activates it. Until live activation is separately approved and verified, complete the manual GitHub Conversation notice and Notion routing. Timeout, interruption or ambiguous effects require durable-state reconciliation; do not restart or auto-resume a task to obtain handoff success.

Incident: R2-CLEAN-07C3C6C, 2026-11-30 — initial process waited on stdin with no thread or source edits; closing stdin yielded actual startup events. [Task record](https://app.notion.com/p/422f92014abd81318ee8d69aa642a5b2).


## 6. Automation preparation and manual fallback

Automation remains disabled by default. For the separately approved trusted
DEVELOPMENT pilot, the operator may pass `--automation-authorization PATH` on
`start` or `resume` in addition to the ordinary dispatch authorization.
No environment flag or receipt activates it. Use a fresh private regular JSON
file (mode 0600, owned by the dispatcher user, no symlinks) for each invocation.
The file contains exactly:

- `assignment`: exact verified dispatch authority fields (including session and
  prior_invocation for resume);
- `pins`: page, revision (approved digest), revision_heading, status_property,
  workflow_id, workflow_blob, github_actor, notion_actor;
- `github_account_id`, `github_repository_id`: independently verified numeric IDs;
- `approved_blocks`, `trusted_log_hosts`: independently verified string lists.

To prepare it, put the five independent fields (`pins`, `github_account_id`,
`github_repository_id`, `approved_blocks`, `trusted_log_hosts`) in a private
mode-0600 JSON input outside the worktree. With the same ordinary start/resume
arguments and authorization intended for this invocation, run the dispatcher
with `--automation-inputs INPUT --prepare-automation-authorization OUTPUT`.
This verifies the assignment and writes a new private manifest without launching
Codex. It never overwrites a file. Verify the independently sourced pins and then
use the same invocation arguments with `--automation-authorization OUTPUT`.
Every correction needs fresh authorization, inputs and output.

The launcher snapshots the manifest and checks its assignment against preflight
before execution; missing, invalid or mismatched inputs refuse the dispatch.
For opt-in only, the prompt directs Coder to `receipt-context --task TASK
--invocation RUN`, which reads task, branch, base and invocation from the private
dispatch record, page/revision from its opt-in snapshot and the unique session
from recorded `thread.started`. Resume must match the recorded session. A missing,
partial, duplicate or inconsistent record refuses context; follow manual blocker
handling, never guess. Obtain PR number and HEAD from actual publication. Supply
this context and only verified checks to the installed `github-coder --receipt-v1`.

After execution locks are released, the launcher checks latest successful terminal
event, zero exit, clean HEAD and session/invocation from the registry; only then
does it authenticate dedicated Automation identities and invoke the existing
engine. The completed dispatch response is preserved.

Compose provisions dedicated Automation ENV/PEM from the existing host
credentials directory. The approved r2 development trust model accepts the
shared node UID: Coder can access those credentials and registry; this is NOT
OS-enforced credential or authority isolation. Never use this as a production
security boundary or substitute another identity. Do not activate the pilot
until the separate Owner gate, verified pins/grants and receipt producer sync.

Receipt v1 remains an authenticated declaration, not independent local PASS or
TL acceptance. Exactly one current receipt is required. Well-formed receipts
from earlier invocations of the same task, branch, PR and session may remain in
the Conversation, including their previous HEAD/revision. They cannot substitute
for the current receipt. Current duplicates/conflicts, future invocations,
malformed receipts and mismatched actors/bindings refuse handoff. Each correction
needs fresh invocation authorization and a receipt bound to its current HEAD.
The installed receipt-v1 skill must be synchronized and verified before a separately authorized pilot.

Until the separately approved pilot is verified, use the current
manual Coder verification, Draft PR, exact HEAD/base/merge CI evidence, GitHub
Conversation notice and Notion routing. Independent TL reviews; Owner alone
merges. On pending, timeout, interruption or partial effects, preserve journals
and reconcile before retry; do not replay uncertain writes. Roll back a future
opt-in by withholding trusted inputs and returning to the default manual path,
without deleting state or restarting a task to bypass authorization. No live
activation or deployment is authorized by this preparation work.


### Pilot checklist (future authorization only)

Before a pilot, verify the installed Coder skill includes `--receipt-v1`, rebuild
the image under separate deployment authority, and verify installed code, distinct
Automation/Coder identities, least-privilege grants, workflow and task pins.
Select one separately approved LOW-risk task, prepare fresh private inputs and
manifest, and confirm the manual fallback owner and rollback plan. On any missing
evidence or uncertain effect, stop and reconcile the existing journals; withhold
opt-in and use manual handoff. Do not delete state, auto-resume or merge. This
checklist is preparation, not authority to deploy or activate the pilot.
