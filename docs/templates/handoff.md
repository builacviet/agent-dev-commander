# DEVELOPMENT Draft PR handoff

- Task ID and approved Notion URL:
- Repository / approved base SHA / exact tested implementation SHA / final pushed HEAD:
- Actual authenticated actor and model/effort (or manual implementation):
- Implementation summary and AC-to-code/test mapping:
- Actual diff vs approved scope; protected approvals; bounded related paths and risk; no extras or list them:

| Check | Command or run URL | Tested SHA / environment | Result and counts | Limitations |
| --- | --- | --- | --- | --- |
| Local focused/full verification | | | | |
| Push CI | | | | |
| PR merge-ref CI | | | | |

Self-review each: acceptance/regression, scope, architecture/clean code, validation, security/external effects, tests/CI. Mark PASS / FAIL / N/A / NOT VERIFIED with evidence. Include fixes, blockers and unverified assumptions. Never expose credentials or reproduce sensitive logs.

PR_OPENED / CI_PENDING until required exact CI checks are observed. READY_FOR_TL_REVIEW only after required gates; short routing notices in Notion link to the PR. TL reviews exact HEAD independently; any changed HEAD invalidates evidence. Owner alone merges.
