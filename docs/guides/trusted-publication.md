# Trusted publication: blocked pending independent custody

08B2 currently adds this operator guide only. The reviewed 08B1 snapshot and
validation core remains unchanged. No publisher, adapter, session or journal
implementation is supplied. Local checks do not establish live feasibility,
publication, CI success or independent review.

## Exact blocker

The installed GitHub Coder Skill already provides identity, exact-path commit,
normal push of the assigned branch and Draft PR creation. Its commit operation
runs `git add` and `git commit --only` against mutable checkout paths. It cannot
bind those reads to an independently verified immutable snapshot under exclusive
trusted custody, or independently establish safe Git config/hooks/filters and
the expected commit parent/full tree/bytes/modes before push. Invoking it in the
Coder worktree would not meet the approved trust boundary. Environment stripping
or ordinary same-UID filesystem access does not supply that boundary.

There is no approved, verified custody and observation route here. Do not invoke
helper writes or load candidate code/tests with credential authority. An adapter,
safety flags or a fake backend cannot supply the missing capability. The unused
08B2 implementation and its simulated-publication tests have been removed.

## Operator sequence after the blocker is resolved

1. Obtain a separately approved and independently verified custody/verification
   route, plus an exact publication grant. Keep reviewed control code separate
   from candidate data. Authenticate current task/repo/base/branch/actor approval
   and independent verification evidence; bind them to the exact snapshot bytes,
   modes, deletions and digest. Reconcile the pinned base with current main and
   prospective merge-ref state before publication; no rebase/merge is authorized
   by this guide. Do not change privileges or the installed skill without approval.
2. Hold the candidate in custody that prevents Coder-side concurrent mutation and
   ancestor/symlink substitution throughout publication. Independently verify safe
   Git configuration, disabled hooks/filters/executable helpers, and the complete
   expected tree derived from the approved base plus the exact snapshot.
3. Use the existing installed `github-coder` skill, following its `SKILL.md`:
   select the approved repository explicitly with `--repo`; verify `identity`;
   use `commit --message MESSAGE -- EXACT_PATHS` in the separately trusted task
   checkout. Read back the actual commit parent, complete tree, changed bytes and
   modes, author and committer against independent evidence before any push.
4. Use the existing `push --branch ASSIGNED_BRANCH` only after those checks.
   Independently confirm remote HEAD and actual Coder push attribution. Inspect
   all matching PRs for the assigned repository/branch, completing pagination,
   including closed/non-Draft PRs; stop on duplicate, incorrect or unclear state.
   Only with confirmed absence and no uncertain prior attempt use the existing
   `pr-create --branch BRANCH --title TITLE --body-file FILE`. Prepare its body
   under trusted control outside candidate custody; verify the returned PR's
   creator, exact head/base, open state and Draft status independently.
5. Record each attempted operation and observed result in trusted operator records.
   After any ambiguous commit/push/PR response or restart, stop writes and manually
   reconcile local Git objects, remote branch and the complete PR scan. Never
   blindly repeat, force-push, overwrite or create another PR. The helper's
   `pr-status --number NUMBER` checks a known PR; it does not discover an unknown
   creation result or provide the independent custody/full-tree/push-actor checks.
   Missing read capabilities remain blockers, not permission to infer success.

After a separately authorized live publication, collect both exact push and PR
merge-ref CI evidence and obtain independent TL review of current HEAD. Owner
alone merges. This guide authorizes none of those effects and claims no live E2E.
