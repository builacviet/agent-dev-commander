# Commander Remote → Codex CLI dispatch runbook

**Route:** `COMMANDER_REMOTE` only. **Audience:** Tech Lead operating manual DEVELOPMENT through Desktop Commander Remote. This is not the Agent Workflow product's Controller/Worker dispatch, Owner-pasted Codex Desktop prompts, or another direct handoff. Common task authorization, Coder verification, TL review and Owner-only merge still apply; see the [Tech Lead SOP](https://github.com/builacviet/agent-workflow/blob/main/docs/guides/techlead-operating-procedure.md).

## 1. Preflight

- Read the approved Notion task and relevant repository instructions. Confirm task ID, scope, publication grant, approved model/effort, device, repository, exact fetched `origin/main` SHA, dedicated branch/worktree and current Git state. Do not change the shared main checkout.
- Use the configured GitHub Coder skill's supported dedicated task checkout convention: `/workspace/<repository>/.worktrees/<task>` on a `codex/*` branch. For `agent-dev-commander`, use `/workspace/agent-dev-commander/.worktrees/<task>`. Keep logs outside that checkout. Verify the actual resolved path, repository, branch and publication prerequisites against the installed skill before dispatch; a verified identity does not establish Git metadata write access. Use read-only checks, not a trial commit or push. If prerequisites do not match, stop and resolve the approved assignment before implementation. Never rename or relocate an active checkout or weaken the skill's checks. For an existing blocked task, reconcile its stopped session and preserve its diff, index and logs; any worktree relocation requires an approved assignment amendment and revalidation.
- Reconcile existing process/session, branch, worktree, and PR before starting; never run two sessions for the same task concurrently.
- Keep a dedicated task log directory outside the worktree with restricted permissions. Save the approved prompt, events, stderr, final result and exit status; do not expose credentials or unfiltered logs.

## 2. Launch and resume

Remote may keep stdin open even when a prompt is supplied as an argument. **Always redirect stdin from `/dev/null`** for noninteractive `codex exec` and `codex exec resume`. Set `run_dir` to the existing approved task log directory and run from the verified task worktree. The following examples use Terra/Medium only for illustration. Use the task's approved model, effort, sandbox and network settings. For an Owner-authorized Auto-review invocation, pass both native reviewer options at launch; a prompt alone cannot set them.

```bash
codex exec -m gpt-6.1-terra \
  -c 'model_reasoning_effort="medium"' \
  -c 'sandbox_mode="workspace-write"' \
  -c 'sandbox_workspace_write.network_access=true' \
  -c 'approval_policy="on-request"' \
  -c 'approvals_reviewer="auto_review"' \
  --json -o "$run_dir/final.txt" \
  "$(cat "$run_dir/assignment.txt")" \
  </dev/null >"$run_dir/events.jsonl" 2>"$run_dir/stderr.log"
rc=$?
printf '%s\n' "$rc" >"$run_dir/exit-code"
```

Capture the exit status even on failure (do not let `set -e` skip the capture). For example, wrap the command in an `if ...; then rc=0; else rc=$?; fi` when errexit is active. On resume, verify that the prior turn stopped, set `session_id` to its verified ID and `run_dir` to a new per-resume log directory containing the approved follow-up assignment. Preserve previous logs.

```bash
if codex exec -m gpt-6.1-terra \
  -c 'model_reasoning_effort="medium"' \
  -c 'sandbox_mode="workspace-write"' \
  -c 'sandbox_workspace_write.network_access=true' \
  -c 'approval_policy="on-request"' \
  -c 'approvals_reviewer="auto_review"' \
  --json -o "$run_dir/final.txt" \
  resume "$session_id" "$(cat "$run_dir/assignment.txt")" \
  </dev/null >"$run_dir/events.jsonl" 2>"$run_dir/stderr.log"; then
  rc=0
else
  rc=$?
fi
printf '%s\n' "$rc" >"$run_dir/exit-code"
```

Use the same applicable task-approved settings on resume. Network access in these examples is the previously verified approved setting, not a new network grant. Never broaden sandbox or credential permissions to fix launch issues.

## 3. Native approval and the verified publication route

Codex CLI 0.161.0 was exercised with the official Auto-review (Approve for me) reviewer during the Owner-approved resume of R2-CLEAN-07C3C6D. The existing GitHub Coder Skill performed identity, commit, normal push and one Draft PR; local tests and both hosted CI events passed. [Evidence: Agent Workflow PR #193](https://github.com/builacviet/agent-workflow/pull/193). This is evidence of one successful DEVELOPMENT run, not a general grant or production isolation proof. Commander PR #7 was closed unmerged; no replacement publisher is required for this route.

For a task whose approved execution record explicitly permits native Auto-review, use `approval_policy="on-request"` and `approvals_reviewer="auto_review"` as the preferred per-invocation reviewer settings for both launch and resume. Otherwise retain the authorized reviewer mode; stop if the necessary mode is unavailable or not approved. Preserve the existing sandbox, rules and task scope. In the assignment, tell Coder to request required native approvals, respect the reviewer decision and report a blocker on denial. Do not put reviewer configuration instructions solely in the Coder prompt. Reconcile previous failed or ambiguous effects before resuming. Respect actual reviewer denials; stop rather than switching identities, expanding permissions or retrying a denied operation. Do not confuse Codex execution approval with independent GitHub technical review or Owner merge approval. The approved launch/resume settings and actual outcome belong in task evidence. This document records the verified route; it does not change default configuration or authorize future requests.

For tests using synthetic secret files, check that the disposable pytest temporary directory has no Git root ancestor. If the sandbox prevents the required test setup, use only the approved native permission mechanism or report a blocker; never change the secret guard to make tests pass.

## 4. Verify actual startup

- Process creation or a live PID alone means `STARTING / NOT VERIFIED`, not `RUNNING`.
- Inspect JSON events for `thread.started` with its `thread_id`, `turn.started`, and evidence of actual execution/progress. Check liveness and sanitized initialization errors. For a resumed turn, verify the existing session identity. Record task, session ID, worktree, launch time and log location before declaring `RUNNING`.
- If stderr says `Reading additional input from stdin...` and events remain empty, check the exact process and cwd, whether a thread exists, and Git status. If no thread exists and the worktree is unchanged, stop only that stuck task process, preserve old logs, and relaunch once with stdin closed. If a thread exists, reconcile and resume it after the previous turn stops. Ambiguous or repeated failures require a blocker report, not blind retries or a container restart.

## 5. Reconcile status and handoff

On a status check, inspect the same session/event log, process and exit code, Git status/diff, final response, and PR/CI when applicable. Distinguish `STARTING`, `RUNNING`, `BLOCKED`, `PR_OPENED / CI_PENDING`, and `READY_FOR_TL_REVIEW` by actual evidence. A zero exit code alone does not prove implementation, tests, or publication. Resume the same session after authorized blocker resolution; preserve prior evidence. A Notion MCP OAuth warning is not proof that the separate Coder skill credentials failed; verify the dedicated actor separately without exposing secrets. Do not imply chat is monitoring in the background.

Required Coder handoff, exact push and PR merge-ref CI, independent TL review and Owner-only merge remain unchanged. No new grants, runtime stages or automatic dispatch are introduced by this runbook. Record reviewer mode, actual approval outcome, and whether manual intervention was required.

Incident: R2-CLEAN-07C3C6C, 2026-11-30 — initial process waited on stdin with no thread or source edits; closing stdin yielded actual startup events. [Task record](https://app.notion.com/p/422f92014abd81318ee8d69aa642a5b2).
