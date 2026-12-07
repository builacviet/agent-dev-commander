# Local verification prerequisites

**Scope:** Commander local checks and optional target-specific verification using Commander-provisioned tools. The PostgreSQL 16 example below applies to manual DEVELOPMENT of Agent Workflow, not to Commander itself or every target repository. For Commander changes follow the [local engineering verification baseline](../conventions/engineering-standards.md#verification); for other repositories follow their approved verification contract. This image provides tools; it does not run the product, a test database service or an orchestration engine.

## Commander local checks

From the assigned Commander source worktree, verify the actual interpreter and imports before running the approved final-candidate checks. The image provisions `/opt/commander-venv/bin/python`; use that tooling environment, without installing project dependencies into it. `pytest.ini` includes `app` and repository root. Architecture checks are included in full pytest.

```sh
python --version
python -m ruff --version
python -m pytest --version
PYTHONPATH=app python -c 'import commander; print(commander.__file__)'
python -m ruff check .
python -m ruff format --check .
python -m pytest -q --basetemp /tmp/commander-doc-02a-pytest
bash -n app/entrypoint.sh
python -m json.tool security/seccomp-default.json >/dev/null
python -m json.tool security/seccomp-codex.json >/dev/null
git diff --check
```

Replace the example `--basetemp` with a new task-owned disposable directory for each attempt, outside Git ancestors; pytest may clear that directory. Use synthetic fixtures only. Native sandbox restrictions and reviewer decisions still apply. For documentation tasks, also verify Markdown paths/anchors and source consistency, and audit the exact approved path envelope. Full checks remain required when the approved task calls for them.

Docker context, Compose rendering and image smoke are credential-free hosted checks; do not run local Docker or the normal stack without separate authority. The synthetic Docker-context test is skipped locally unless explicitly enabled with an authorized engine. Record skips and other unavailable checks as NOT VERIFIED. Follow canonical [verification and CI provenance](../conventions/engineering-standards.md#verification) and [manual handoff](../roles/coder.md#finish-and-hand-off); a summary from the Coder skill does not supply per-job tested-merge proof. TL supplies evidence unavailable through authorized Coder tools.

The remainder of this guide concerns optional Agent Workflow verification and does not add PostgreSQL checks to Commander tasks.

## Provisioning

- The Debian bookworm image installs PostgreSQL 16 server and client packages from the [official PostgreSQL APT repository](https://www.postgresql.org/download/linux/debian/), using a repository-scoped signing key. The major version matches the Agent Workflow hosted PostgreSQL job; patch versions can differ and must be recorded in evidence.
- Automatic default cluster creation is disabled. The image build checks that no packaged cluster exists and that the nonroot user can access the versioned PostgreSQL binaries.
- The fixed tool directory is `/usr/lib/postgresql/16/bin` (`postgres`, `initdb`, `pg_ctl`, `psql`, `pg_isready`). The Commander virtual environment remains tooling-only. Install candidate dependencies in an authorized private Python 3.11 environment, not in the shared Commander environment.
- Owner must review, merge and rebuild the approved Commander image using the existing deployment procedure. The existing workspace and dispatch/session state must be preserved. A merged Dockerfile or a successful hosted build does not prove the running Commander uses the new image.

## Verification boundary

Agent Workflow now provides its repository-owned [local candidate verifier](https://github.com/builacviet/agent-workflow/blob/0d3ec9e5c2f0ab64071ba087c708a24caae00a02/scripts/verify_local.py). Its existence on merged main is not proof of readiness in a particular Commander/Coder environment. Follow the target repository's current verified instructions and approved task. Native sandbox execution, authorized dependency installation, database lifecycle and cleanup must be verified for the actual environment; PERF-07 live validation is not established by this documentation.

Each approved attempt must own a private, disposable cluster and database (`workflow_test`) with synthetic credentials, a loopback-only connection, an independently allocated port, and an isolated temporary directory outside Git roots. Run as nonroot. The test database role must not have unnecessary cluster privileges. Never connect to an existing or production database. Never use ambient database settings or credentials to choose a test target.

Keep the current Codex sandbox and supported native approval mechanism. Verify actual sandbox execution; if process startup, loopback connectivity, dependency installation or cleanup is denied or unavailable, report the blocker. Do not weaken security policy, mount a Docker socket, expose a database port, run a privileged container or start a permanent database service. Separate clusters prevent accidental data sharing; they are not a new security sandbox against hostile same-user processes.

Stop and reconcile only the exact attempt's resources on success, failure, cancellation or interruption. Preserve the task worktree, session, other attempts and sanitized evidence. Do not delete database directories before confirming the owned server is stopped.

## Evidence

The existing Commander hosted image build must succeed; its tool checks do not exercise the new PostgreSQL server lifecycle. After Owner rebuild, verify the actual installed version and nonroot tool availability, then verify the authorized Agent Workflow local lifecycle and tests in the actual Coder environment. Record tested snapshot, interpreter/dependencies, PostgreSQL version, command outcomes and cleanup.

Agent Workflow's Docker-dependent Compose smoke remains in GitHub CI. Worker Runtime E2E is Owner-local when required by the approved task. Required hosted exact-HEAD and PR merge-ref checks remain unchanged. Report unavailable local checks as NOT VERIFIED; do not describe this environment as full CI equivalence.
