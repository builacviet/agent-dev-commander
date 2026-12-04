# Commander Remote → Codex CLI dispatch runbook

**Route:** `COMMANDER_REMOTE` only. **Audience:** Tech Lead operating manual DEVELOPMENT through Desktop Commander Remote. This is not the Agent Workflow product's Controller/Worker dispatch, Owner-pasted Codex Desktop prompts, or another direct handoff. Common task authorization, Coder verification, TL review and Owner-only merge still apply; see the [local Team Lead instructions](../roles/team-lead.md). When operating on another repository, follow its approved task and governing repository instructions as well.

## 1. Preflight

- Read the approved Notion task and relevant repository instructions. Confirm task ID, scope, publication grant, approved model/effort, device, repository, exact fetched `origin/main` SHA, dedicated branch/worktree and current Git state. Do not change the shared main checkout.
- Use the configured GitHub Coder skill's supported dedicated task checkout convention: `/workspace/<repository>/.worktrees/<task>` on a `codex/*` branch. For `agent-dev-commander`, use `/workspace/agent-dev-commander/.worktrees/<task>`. Keep logs outside that checkout. Verify the actual resolved path, repository, branch and publication prerequisites against the installed skill before dispatch; a verified identity does not establish Git metadata write access. Use read-only checks, not a trial commit or push. If prerequisites do not match, stop and resolve the approved assignment before implementation. Never rename or relocate an active checkout or weaken the skill's checks. For an existing blocked task, reconcile its stopped session and preserve its diff, index and logs; any worktree relocation requires an approved assignment amendment and revalidation.
- Reconcile existing process/session, branch, worktree, and PR before starting; never run two sessions for the same task concurrently.
- Keep a dedicated task log directory outside the worktree with restricted permissions. Save the approved prompt, events, stderr, final result and exit status; do not expose credentials or unfiltered logs.

## 2. Launch and resume

Use `scripts/codex_dispatch.py` as the invocation reference. It requires Python 3.11+, Linux, Git and exactly Codex CLI 0.174.0. The operator must independently verify the approved task, identity, authorization and network setting before each invocation. An authorization record is evidence supplied by the operator; it is not a grant and the CLI cannot authenticate the record's author. Never use this tool to widen an approval or override a native reviewer denial.

Prepare a private UTF-8 prompt and a private JSON authorization record outside every Git worktree. The record must contain `approved: true`, `operation` (`start` or `resume`), `task`, `repository` (`owner/name`), `base` (full SHA), `branch`, resolved `worktree`, `model`, `effort`, `network` (`"true"` or `"false"`), `reviewer` (`"auto_review"`), and `prompt_sha256` (lowercase SHA-256 of the exact prompt bytes). A resume record must also include the independently verified `session` UUID and `prior_invocation` (the latest run directory name, such as `run-000001`). Each resume authorization is consumed by creating the next run and cannot authorize another resume. Obtain a fresh TL authorization for each resume. Specify the approved model and reasoning effort each time; there are no defaults.

```bash
python scripts/codex_dispatch.py start \
  --task "$task" --repository "$repository" --base "$base" \
  --branch "$branch" --worktree "$worktree" --model "$model" \
  --effort "$effort" --network "$network" --prompt "$prompt_file" \
  --authorization "$authorization_file"
python scripts/codex_dispatch.py status --task "$task"
python scripts/codex_dispatch.py resume \
  --task "$task" --repository "$repository" --base "$base" \
  --branch "$branch" --worktree "$worktree" --model "$model" \
  --effort "$effort" --network "$network" --prompt "$prompt_file" \
  --authorization "$authorization_file" --session "$session_id"
```

The command waits for the child and closes its stdin. Check status separately while it runs. The fixed per-user registry is `~/.local/state/commander-dispatch`; it must be private, outside Git roots and worktrees, and on a local filesystem that supports `flock`. Do not change HOME between invocations or delete, move or edit state to bypass duplicate prevention. Each run retains the prompt, raw events, stderr, final message, invocation metadata, process identity and exit outcome. These files can contain sensitive data; restrict access and never copy raw contents into a handoff. Publication credentials remain subject to their existing trust boundaries.

`RUNNING` requires the matching thread, turn start, progress and live child identity. A stopped process or zero exit is not proof of task completion, publication or CI. Status reports change evidence as unchanged, changed, or unknown using before/after HEAD and worktree cleanliness; a worktree dirty at both points is unknown even if its contents changed. Missing, malformed or interrupted evidence is ambiguous: preserve it and request independent reconciliation; do not retry automatically. Status token totals come only from event usage records. Missing fields remain unknown, reasoning is not added to output, and identical event records make aggregate totals unknown because equal but distinct turns cannot be distinguished from replays without event identities. No quota or cost is inferred.

## 3. Native approval and the verified publication route

The current pin is [Codex CLI 0.174.0](https://github.com/openai/codex/releases/tag/rust-v0.174.0). This version synchronization preserves the existing launch/resume arguments and exact version gate. Real binary version and argument parsing checks, and fake CLI lifecycle/event tests, establish only those respective compatibility surfaces. Actual model start/resume events, effective approval policy, saved-session reviewer inheritance and native approval outcomes under 0.174.0 remain NOT VERIFIED until a separately authorized isolated live pilot. The release notes describe approval/resume changes; help parsing cannot verify their effective behavior. Hold deployment pending independent TL assessment of that evidence gap. This maintenance task does not deploy the CLI, migrate sessions, resolve a previous denial or authorize retrying a denied operation.

Codex CLI 0.161.0 was exercised with the official Auto-review (Approve for me) reviewer during the Owner-approved resume of R2-CLEAN-07C3C6D. The existing GitHub Coder Skill performed identity, commit, normal push and one Draft PR; local tests and both hosted CI events passed. [Evidence: Agent Workflow PR #193](https://github.com/builacviet/agent-workflow/pull/193). This is evidence of one successful DEVELOPMENT run, not a general grant or production isolation proof. Commander PR #7 was closed unmerged; no replacement publisher is required for this route.

For a task whose approved execution record explicitly permits native Auto-review, use `approval_policy="on-request"` and `approvals_reviewer="auto_review"` as the preferred per-invocation reviewer settings for both launch and resume. Otherwise retain the authorized reviewer mode; stop if the necessary mode is unavailable or not approved. Preserve the existing sandbox, rules and task scope. In the assignment, tell Coder to request required native approvals, respect the reviewer decision and report a blocker on denial. Do not put reviewer configuration instructions solely in the Coder prompt. Reconcile previous failed or ambiguous effects before resuming. Respect actual reviewer denials; stop rather than switching identities, expanding permissions or retrying a denied operation. Do not confuse Codex execution approval with independent GitHub technical review or Owner merge approval. The approved launch/resume settings and actual outcome belong in task evidence. This document records the verified route; it does not change default configuration or authorize future requests.

For tests using synthetic secret files, check that the disposable pytest temporary directory has no Git root ancestor. If the sandbox prevents the required test setup, use only the approved native permission mechanism or report a blocker; never change the secret guard to make tests pass.

## 4. Verify actual startup

- Process creation or a live PID alone means `STARTING / NOT VERIFIED`, not `RUNNING`.
- Inspect JSON events for `thread.started` with its `thread_id`, `turn.started`, and evidence of actual execution/progress. Check liveness and sanitized initialization errors. For a resumed turn, verify the existing session identity. Record task, session ID, worktree, launch time and log location before declaring `RUNNING`.
- If startup evidence is missing or stderr indicates a stalled invocation, inspect the exact process, session, cwd and Git state. Preserve all evidence and seek independent reconciliation. Do not relaunch or resume automatically; ambiguous failures require a blocker report.

## 5. Reconcile status and handoff

On a status check, inspect the same session/event log, process and exit code, Git status/diff, final response, and PR/CI when applicable. Distinguish `STARTING`, `RUNNING`, `BLOCKED`, `PR_OPENED / CI_PENDING`, and `READY_FOR_TL_REVIEW` by actual evidence. A zero exit code alone does not prove implementation, tests, or publication. Resume the same session after authorized blocker resolution; preserve prior evidence. A Notion MCP OAuth warning is not proof that the separate Coder skill credentials failed; verify the dedicated actor separately without exposing secrets. Do not imply chat is monitoring in the background.

Required Coder handoff, exact current PR HEAD/current target base and tested synthetic PR merge-ref evidence for both required Commander jobs, independent TL review and Owner-only merge remain required. Commander PR CI runs on opened/reopened/synchronize into main, including Draft PRs. Publish the authorized Draft after local verification while CI is absent/pending; missing/pending/failed/stale CI blocks readiness and merge, not Draft publication or authorized correction pushes. Preserve strict main base freshness and reject stale HEAD/base. After activation there is no branch-only push, Ready-transition or main-postmerge CI. The current BASE policy governs the transition candidate; record any push runs separately. Verify merged main and an approved subsequent pilot before claiming operational activation. Agent Workflow keeps its separate active policy. No new grants, runtime stages or automatic dispatch are introduced by this runbook. Record reviewer mode, actual approval outcome, and whether manual intervention was required.

Incident: R2-CLEAN-07C3C6C, 2026-11-30 — initial process waited on stdin with no thread or source edits; closing stdin yielded actual startup events. [Task record](https://app.notion.com/p/422f92014abd81318ee8d69aa642a5b2).
