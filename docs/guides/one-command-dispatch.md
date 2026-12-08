# One-command dispatch

The trusted operator can start an approved task without constructing per-task
authorization JSON, collecting workflow metadata, or passing an arbitrary prompt:

```sh
python app/scripts/one_command_dispatch.py \
  --approved-snapshot /private/approved.json --settings /private/shared.json \
  --checkout /repos/commander --worktree /worktrees/task --artifacts /private/task
```

This is an explicit operator entry point under the existing same-UID trust model,
not a Coder API or an approval producer. Input files must be owned by the operator,
private (0600), bounded JSON, outside mutable task control. Do not pass Coder-authored
snapshots. The independently approved snapshot uses LEAN-01 `ApprovalSnapshot`
fields: task, page (UUID), revision (approved contract digest), base, approved_intent
(all `ApprovedIntent` fields), and approved_blocks (UUID list). Only start is supported.

Shared JSON has `preparation` (the existing `PreparationSettings` fields, with
trusted_log_hosts as a list) and `github_identity` (existing pinned account_id and
repository_id). These are operator deployment settings, not metadata to collect
for each task. Authentication reuses the existing GITHUB_AUTOMATION_APP_ID,
GITHUB_AUTOMATION_INSTALLATION_ID, GITHUB_AUTOMATION_PEM_PATH and
NOTION_AUTOMATION_TOKEN configuration and existing pinned identity checks.
No credentials belong in either JSON file. No deployment or live activation is
implied by this command; existing separately approved launcher prerequisites apply.

Worktree/artifact parents must already exist. Both destinations and the branch
must be fresh. Failures leave evidence for manual reconciliation; there is no
automatic reset, removal, overwrite, branch adoption or retry. The template
`templates/dispatch/start-v1.txt` must exist at the exact approved BASE; a task whose
BASE predates the template fails closed. Mutable checkout templates are ignored.
Prompt and manifest stay private outside the worktree. LEAN-01 resolves metadata,
verifies the current revision, and binds the generated artifacts. The existing
manifest writer, launcher, execution preflight, locks and duplicate prevention run
unchanged. The legacy start/resume/status CLI remains available.

The command emits one JSON object with task, status, invocation (if observed), and
a sanitized error. It observes startup for at most one second, never waits for the
Coder turn or polls CI. `starting` is not proof of execution. `running` requires
matching registry binding, inherited lock and live process starttime evidence.
`stopped` and `refused` require inspection of private logs/registry before retrying.
Linux is required for the existing POSIX private-file, fcntl and /proc primitives;
Windows can run fake-provider unit tests but cannot verify live startup.
