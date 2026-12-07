# Deterministic preparation seam

LEAN-01 provides a callable preparation path, separate from dispatch execution:

```python
from commander.composition.preparation_deps import preparation_dependencies
from commander.composition.preparation_manifest import manifest_values

operation = preparation_dependencies(
    snapshot,
    settings,
    artifacts=trusted_generated_artifacts,
    github=authenticated_read_github,
    notion=authenticated_read_notion,
    exchange=exchange,
)
prepared = operation.execute(assignment_request)
values = manifest_values(prepared)
```

`ApprovalSnapshot` is trusted input from the approval authority. Its task, page,
contract digest, BASE and `approved_intent` must be independently approved.
The intent pins execution policy and, for resume, session/prior invocation.
Trusted Commander orchestration supplies separate `RuntimeArtifacts` after
approval: the resolved worktree and digest of the generated prompt. Never accept
these artifacts from the Coder or derive them from an untrusted dispatch request. Nested Notion block IDs
belong to `snapshot.approved_blocks`. Never build an expected approval from an
unverified live response. Snapshot production is reserved for LEAN-03.

`PreparationSettings` is reusable, non-secret configuration for the contract
heading, status property, dedicated Automation actor pins and allowed log hosts.
Existing credential ENV variables and PEM mounts remain unchanged. The factory
accepts existing authenticated read identities; it does not authenticate
Automation before dispatch or enable live Automation.

Preparation builds internal `AuthorizationEvidence` from approved intent and trusted runtime artifacts,
reuses `AssignmentPreflight` and its prompt/Git checks, then verifies the complete
current Notion revision, Task ID, Owner Gate and eligible status. GitHub account,
repository and workflow IDs are resolved by bounded GETs. The workflow blob is
resolved at the exact approved BASE, never a mutable branch. Invalid, stale,
incomplete or unavailable evidence refuses preparation.

On the existing Linux launcher route, pass `prepared.assignment`, `values` and a
fresh private destination outside the worktree to
`composition.ci_handoff_deps.write_manifest`. Both this path and the legacy
`prepare_manifest` path use the same exclusive writer and existing `launcher`
validation. The writer refuses replacement and removes only its newly created
file on failed validation. It does not write dispatch registry/history.

Preparation is read-only and deterministic for identical trusted inputs and
provider evidence. It does not consume an invocation or reserve a task. Dispatch
execution retains its preflight, registry, locks, duplicate prevention and
post-exit authentication/reconciliation. Preparation success is not a dispatch or
publication grant. One-command CLI orchestration and prompt templates are
reserved for LEAN-02; CI reader changes are reserved for LEAN-04.

Windows checks cover preparation and preflight with synthetic providers. The
private POSIX writer, execution/registry and full Linux regression suite remain
hosted CI checks; no Windows lock emulation is introduced.
