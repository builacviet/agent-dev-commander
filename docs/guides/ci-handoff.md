# Deterministic CI handoff — PERF-05 implementation increment

This increment contains an offline-tested decision core, GitHub/Notion adapter,
and post-exit dispatcher integration. **Live Automation is disabled in code.**
There is no environment or CLI activation override. Current Coder instructions,
local verification, exact push/PR CI handoff, independent TL review and
Owner-only merge still apply to this implementation PR. This is not PERF-05 Done.
Governance sync across both repositories and installed skills, separately approved
deployment, verified Automation identities/permissions and a live PASS/FAIL pilot
remain prerequisites for activation. Do not change the activation constant as an
operator workaround.

## Existing evidence and responsibilities

The dispatcher already persists `invocation.json`, `events.jsonl`, and
`outcome.json` after `process.wait()`. Its zero status-command exit means the read
succeeded; stopped/zero-exit execution alone does not prove publication. The new
core requires one successful terminal turn, zero Codex exit, clean changed HEAD,
latest explicitly authorized invocation, verified current Draft PR and task.
Existing Coder skills publish and record local checks/self-review. Automation
collects deterministic CI evidence only; it cannot establish AC correctness from
CI success. No extra service, LLM, webhook or Agent Skill is introduced.

The optional `--ci-handoff-authorization PATH` on `start`/`resume` reads a separate
operator-approved record before launching Codex. The dispatcher releases its
execution locks after writing the existing outcome, then calls the handoff once.
Handoff reacquires registry and task locks nonblockingly, preventing concurrent
execution/reconciliation. The optional result appears as `ci_handoff` in the
launch result, preserving Codex return semantics and read-only `status`. Omission
returns `DISABLED`; this increment's explicit opt-in returns
`RECONCILE_REQUIRED` without reading Automation credentials or contacting APIs.
Invocation/outcome/state schemas and the existing resume protocol are unchanged.

## Authorization and future reconciliation

The following is a schema example, not execution authorization. Keep the actual
record private and outside all Git worktrees. The operator must independently
verify the task, complete approved scope and publication evidence. A local JSON
record cannot authenticate its author and is never a replacement for Owner
approval. All exact paths must be enumerated; prefixes/globs are unsupported.

```json
{
  "approved": true,
  "task": "TASK-ID",
  "repository": "builacviet/agent-dev-commander",
  "approved_base": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "launch_base": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "branch": "codex/task-id",
  "worktree": "/workspace/agent-dev-commander/.worktrees/task-id",
  "invocation": "run-000001",
  "notion_page": "11111111111111111111111111111111",
  "notion_contract_sha256": "operator-verified digest of current approved task blocks",
  "allowed_paths": ["scripts/example.py", "tests/test_example.py"],
  "pr_number": 123
}
```

`approved_base` is the original scope/diff base; `launch_base` is the dispatch
base (possibly a TL checkpoint). Neither replaces the other. The adapter checks
both the current PR file list and the complete approved-base comparison,
including old names of renamed files. Moved main does not invalidate a valid
approved diff. Missing ancestry, truncated diffs (including GitHub's 300-file
compare cap), changed scope or stale HEAD stop handoff.

`notion_contract_sha256` is `contract_digest()` of the complete, raw Notion block
list returned by the authenticated children endpoint. The digest pins block IDs,
types and rich text, including current amendments. Nested contracts require
independent reconciliation. The current task page ID, Task ID, Owner Gate
`Approved`, contract digest and eligible Status are reread before each effect.
Initial Status must be `In Progress`; `Review`/`Blocked` are accepted only while
reconciling this same journal's Status intent. External changes such as `Done`
stop handoff.

After the separately approved activation, a trusted operator can perform one
bounded observation/reconciliation with:

```bash
python scripts/ci_handoff_api.py --authorization /private/handoff.json \
  --run /home/node/.local/state/commander-dispatch/TASK-ID/run-000001
```

The current CLI refuses live execution. The implementation observes once per
explicit call, with a 45-second adapter deadline, request timeouts, bounded
pagination and bounded log/JSON reads. Pending CI needs a later explicit call;
there is no background monitor, automatic retry, auto-resume or task completion
claim. Do not keep a Codex turn alive for this future observer. This implementation
PR continues to follow the existing Coder handoff instructions.

## CI provenance and local declarations

Each required job of both the latest exact-HEAD push and latest PR run/attempt
must be present, completed and associated with its real run/attempt. Workflow
paths/job names come from the existing repository workflows. Cancelled, skipped,
ambiguous or missing evidence cannot produce READY_FOR_TL_REVIEW. No CI gate is
changed. PASS needs both successful events; a proved required-job failure reports
FAIL when both events are terminal and fully evidenced. Failure before checkout
or inaccessible logs cannot establish tested SHA and requires reconciliation.

The adapter reads authenticated job logs, requiring a unique checkout and its
`git log -1 --format=%H` output. PR jobs must checkout
`refs/remotes/pull/NUMBER/merge`, match the current merge SHA, and the merge commit
must have current base and HEAD parents in that order. A run's `head_sha` or
`pull_requests` metadata alone is insufficient. Signed job-log redirects receive
no Authorization header, follow no further redirects and must use the bounded
HTTPS log-host allowlist. Raw logs and signed URLs are never persisted/reported.

Read-only investigation of Agent Workflow PR #215, run `47063369240`, attempt 1
confirmed `head_sha=fc17675f561f8e8c2004c7abc23752c006ae1ef5` with
`pull_requests=[]`. The implemented parser found the actual merge checkout
`37aa5a92ce8b25c7e5c2edecd46495242dedf94e` separately in all three required
jobs. This is parser/provenance evidence, not a live Automation pilot. Expired or
changed logs/ref evidence fails closed.

A future participating Coder PR description must contain exactly one block:

```text
<!-- commander-local-evidence
{"task":"TASK-ID","notion_page":"11111111111111111111111111111111","tested_head":"cccccccccccccccccccccccccccccccccccccccc","handoff_status":"PR_OPENED / CI_PENDING","local_verification":"PASS","self_review_recorded":true,"blockers":[]}
-->
```

The PR must be an open same-repository Draft created by the verified Coder bot.
These are Coder declarations, not independent approval or proof of AC. The usual
human-readable AC mapping, commands/counts, scope/security review and limitations
still belong in the description. Installed Coder skills/governance have not yet
been changed to generate this block; that migration needs separate scope.

## Dedicated identities and effects

Future host configuration uses the existing `github.env`/`notion.env` with separate
keys, never Coder/TL/Owner credential fallback:

- `GITHUB_AUTOMATION_APP_ID`, `GITHUB_AUTOMATION_INSTALLATION_ID`
- `GITHUB_AUTOMATION_PEM_PATH=/run/secrets/github-automation-app.pem`
- `GITHUB_AUTOMATION_EXPECTED_BOT_ID` (independently verified numeric bot ID)
- `NOTION_AUTOMATION_TOKEN`, `NOTION_AUTOMATION_EXPECTED_BOT_ID` (verified bot UUID)

The exact App slug is `builacviet-wfc-automation` and Notion name is `AW Automation`.
The adapter verifies App, selected installation/account, non-suspended state,
repository-scoped minted token and exact GitHub permissions: Contents, Actions,
Checks, Pull requests and Metadata **read**; Issues **write**. Wider source-write
permissions are rejected. Only issue-comment POSTs for the verified PR are used;
no source, review, approval or merge writes. Notion effects are comment POST and
Status-only PATCH to `Review` or `Blocked`, never Scope/AC/Owner Gate. Notion
integration capabilities cannot be proven by a read response; verify them through
the separately approved deployment/pilot. Actual bot IDs and live permissions
remain unverified in this increment.

Packaging copies the two feature modules into installed scripts and adds only the
approved read-only `github-automation-app.pem` mount. It does not deploy or read
credential files. The Codex version probe and child launch strip all
`GITHUB_AUTOMATION_*` and `NOTION_AUTOMATION_*` variables. **Same UID and read-only
mounts do not isolate credentials:** the child may still read mounted files. No
sandbox/isolation claim is made, and activation remains blocked pending the
separate deployment decision.

## Effects, crashes and limitations

With proved PASS, the future adapter comments GitHub with exact HEAD, required
job results/tested SHAs and push/PR run links, comments Notion with
READY_FOR_TL_REVIEW and updates Status to `Review`. Proved FAIL uses CI_FAILED,
failed job evidence and `Blocked`. The notices describe CI evidence and routing,
never technical approval. TL review and Owner merge remain independent.

`ci-handoff.json` is a feature-local atomic/fsynced journal beside the existing
outcome. It fingerprints exact evidence, records intent **before** each write,
and verifies returned authors/content. Every write rechecks latest invocation,
clean worktree, current PR/HEAD, CI runs and Notion eligibility. Repeated identical
calls scan complete comment pages, verify marker/body/Automation author and avoid
duplicates. After an ambiguous POST, only a verified existing notice can complete
that effect. If absent/conflicting, stop; never delete the journal or replay POST.
Status intent reconciles only an observed exact target; otherwise it also stops.
Changed run/attempt, HEAD or external status after partial handoff requires
independent reconciliation and cannot overwrite the prior result automatically.

Registry/task locks serialize local writers but do not provide a cross-service
transaction or protect against external GitHub/Notion changes between the final
read and write. These remaining API races and same-UID trust limitations require
the explicit deployment/pilot decision. No claim of exactly-once global delivery
or isolation is made. Preserve ambiguous evidence for the operator/TL; no
automatic resume/blocker handling changes are included.

## Verification and pilot

Run full Ruff lint/format, pytest and shell/security JSON checks before Coder
publication. Synthetic PEM fixtures require a temporary directory with no Git
ancestor. Use native approval if sandbox setup prevents that guard; never bypass
it. Docker build/smoke and real Compose rendering are hosted because Commander
has no local Docker engine. Offline tests exercise both outcome branches,
identity/grant rejection, missing/stale/moved-base evidence, partial writes,
reruns, duplicate/conflicting notices, locks and changed eligibility.

The future PERF-01 pilot must measure post-publication duration, Codex CI polling
count, tokens and rework separately; no savings are claimed here. PR #210's
repeated Coder description/comment is a comparison example, not proof that its
Coder handoff was complete at a later TL-authored HEAD. Real Automation PASS/FAIL,
capabilities, crash reconciliation and the PERF-07 sandbox pilot remain pending.
