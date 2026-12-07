# Manual Coder — Draft PR handoff

**Put this in the GitHub PR description, not a new Markdown file.** GitHub owns implementation, test/CI evidence and review findings. The linked **Notion Current Execution Contract owns approved AC, the risk-based Scope Envelope (PRIMARY / bounded RELATED / PROTECTED), base and publish authorization**; do not copy its full requirements here. Notion Comments are only for questions, status and links. Never include credentials or secret-bearing logs.

## Task and change
- **Task:** `<TASK-ID>` — [approved Notion task](<NOTION-URL>)
- **Implementation (2–5 lines):** `<what actually changed and why>`
- **AC coverage by ID:** `AC-01 PASS → code/test reference; AC-02 NOT VERIFIED → reason`. Do not repeat the AC prose.
- **GitHub PR base / tested implementation SHA / final pushed HEAD:** `<base> / <tested-sha> / <head>` (GitHub identifies current HEAD; state any divergence from Notion base).
- **Actual diff against approved base:** `<inspected; every path is within task PRIMARY or bounded RELATED envelope, or has prior recorded HIGH approval: PASS / FAIL / NOT VERIFIED>`.
- **Added RELATED paths:** `<path → AC reason → LOW/MEDIUM classification → affected caller/test evidence; NONE if no extras>`. HIGH/out-of-envelope changes need the **pre-edit approved Notion task revision**, not a PR-body permission claim.
- **Actor attribution:** `<actual authenticated GitHub author/app; Coder agent role if relevant>`. A role label is not proof of bot authentication.

## Tests and CI (observed evidence only)

| Command or CI run link | Environment / tested SHA / event | Exit / conclusion and pass-fail-skip | Limitations |
| --- | --- | --- | --- |
| `<scoped test / Ruff / architecture>` | `<OS, Python, SHA>` | `<exit; counts>` | `<NONE or NOT VERIFIED + reason>` |
| `<current PR HEAD / current target base / tested synthetic PR merge SHA / transition push HEAD if applicable>` | `<actual event + SHA>` | `<result>` | `<gaps>` |

- Record final-candidate verification from [Coder instructions](../roles/coder.md#finish-and-hand-off) and canonical [CI requirements](../conventions/engineering-standards.md#verification). Include both required jobs' run/attempt, current HEAD/base, tested synthetic merge and checkout provenance. Identify reruns after material changes, distinguish transition push evidence if applicable and keep post-merge deployment/pilot NOT VERIFIED until observed under separate authority. Pending or unavailable evidence is NOT VERIFIED. A new HEAD invalidates old SHA-bound evidence. The manual handoff remains current; a [conditional Automation receipt](../architecture.md#conditional-automation-and-manual-fallback) is an authenticated declaration, not independent local PASS or TL acceptance.

## Concise checked self-review

Each checked item means *inspected*, not automatically passed. Mark each relevant area `PASS / FAIL / N/A / NOT VERIFIED` with a short reason or reference; group irrelevant items as `N/A + reason` for small tasks.

- [ ] **AC / regression / compatibility:** `<verdict; evidence>`
- [ ] **Scope Envelope (PRIMARY/RELATED) / per-path LOW/MEDIUM rationale / protected HIGH approvals / remote publish grant:** `<verdict; approved Notion task revision and actual diff check>`
- [ ] **Clean Code / architecture / lifecycle and state if touched:** `<verdict; findings/fixes or N/A>`
- [ ] **Validation and helper ownership (affected code; otherwise N/A):** `<direct Use Case prerequisites / inbound transport / persisted-state checks; negative tests prove no unauthorized effects; helper ownership or N/A>`
- [ ] **Security / external effects:** `<verdict; issues or NONE>`
- [ ] **Tests / CI coverage and skipped checks:** `<verdict; links or NOT VERIFIED>`

**Self-review fixes:** `<brief or NONE>`. **Risks/blockers:** `<brief or NONE>`. **Requested status:** `PR_OPENED / CI_PENDING`, `READY_FOR_TL_REVIEW` or `BLOCKED`.

**Handoff:** Follow [Coder final handoff](../roles/coder.md#finish-and-hand-off) for updating CI evidence in this PR description, pending status, supported GitHub Conversation events and subsequent Notion routing. Do not submit READY while checks are pending or unverified.
