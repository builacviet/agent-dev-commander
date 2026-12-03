# Local verification prerequisites

**Scope:** manual DEVELOPMENT of Agent Workflow. This image provides tools; it does not run the product, a test database service or an orchestration engine.

## Provisioning

- The Debian bookworm image installs PostgreSQL 16 server and client packages from the [official PostgreSQL APT repository](https://www.postgresql.org/download/linux/debian/), using a repository-scoped signing key. The major version matches the Agent Workflow hosted PostgreSQL job; patch versions can differ and must be recorded in evidence.
- Automatic default cluster creation is disabled. The image build checks that no packaged cluster exists and that the nonroot user can access the versioned PostgreSQL binaries.
- The fixed tool directory is `/usr/lib/postgresql/16/bin` (`postgres`, `initdb`, `pg_ctl`, `psql`, `pg_isready`). The Commander virtual environment remains tooling-only. Install candidate dependencies in an authorized private Python 3.11 environment, not in the shared Commander environment.
- Owner must review, merge and rebuild the approved Commander image using the existing deployment procedure. The existing workspace and dispatch/session state must be preserved. A merged Dockerfile or a successful hosted build does not prove the running Commander uses the new image.

## Verification boundary

The Agent Workflow local verification entrypoint is a separate PERF-07 phase. Until it is implemented and verified, the presence of PostgreSQL binaries alone does not establish local PostgreSQL verification readiness.

Each approved attempt must own a private, disposable cluster and database (`workflow_test`) with synthetic credentials, a loopback-only connection, an independently allocated port, and an isolated temporary directory outside Git roots. Run as nonroot. The test database role must not have unnecessary cluster privileges. Never connect to an existing or production database. Never use ambient database settings or credentials to choose a test target.

Keep the current Codex sandbox and supported native approval mechanism. Verify actual sandbox execution; if process startup, loopback connectivity, dependency installation or cleanup is denied or unavailable, report the blocker. Do not weaken security policy, mount a Docker socket, expose a database port, run a privileged container or start a permanent database service. Separate clusters prevent accidental data sharing; they are not a new security sandbox against hostile same-user processes.

Stop and reconcile only the exact attempt's resources on success, failure, cancellation or interruption. Preserve the task worktree, session, other attempts and sanitized evidence. Do not delete database directories before confirming the owned server is stopped.

## Evidence

The existing Commander hosted image build must succeed; its tool checks do not exercise the new PostgreSQL server lifecycle. After Owner rebuild, verify the actual installed version and nonroot tool availability, then verify the authorized Agent Workflow local lifecycle and tests in the actual Coder environment. Record tested snapshot, interpreter/dependencies, PostgreSQL version, command outcomes and cleanup.

Agent Workflow's Docker-dependent Compose smoke remains in GitHub CI. Worker Runtime E2E is Owner-local when required by the approved task. Required hosted exact-HEAD and PR merge-ref checks remain unchanged. Report unavailable local checks as NOT VERIFIED; do not describe this environment as full CI equivalence.
