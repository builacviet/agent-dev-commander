# Agent Dev Commander

Independent development environment for Tech Lead planning and Codex implementation. It is not the Agent Workflow product runtime. The current repository provides the container environment and an operator-driven DEVELOPMENT route through Desktop Commander Remote and Codex CLI. A real non-interactive resume through commit, push, Draft PR and hosted CI has been verified. Typed dispatch/monitor and offline CI handoff with durable observation/effect journals are merged. Automation is disabled in default dispatch wiring; live activation, credential isolation and an integrated pilot remain NOT VERIFIED. There is no active scheduler or independent local verification/custody.

## Project overview and development entry points

Commander provides deterministic tooling for manual repository DEVELOPMENT: an operator-controlled execution environment, dispatch/resume/status, private invocation evidence and a read-only monitor. The merged CI handoff implementation is conditional; use the current manual handoff. See [architecture](docs/architecture.md#conditional-automation-and-manual-fallback) for wiring, receipt trust and recovery boundaries. Start with [AGENTS.md](AGENTS.md), select your role, then read the mandatory architecture and engineering standards. Use [INDEX](docs/INDEX.md) for task-specific runbooks.

## Source and installed runtime

Runtime source lives in `app/commander/`, thin entrypoints in `app/scripts/`, and container startup in `app/entrypoint.sh`. The image installs the package/launchers under `/opt/commander-monitor` and startup at `/usr/local/bin/entrypoint.sh`. From source use `python app/scripts/codex_dispatch.py --help` or `PYTHONPATH=app python -m scripts.commander_monitor --help`; installed file/module entrypoints run from `/opt/commander-monitor`. `scripts/migrate_dispatch_state.py` remains a standalone Docker-host tool. Dockerfile selects runtime source; `.dockerignore` excludes private/non-runtime categories. See [architecture](docs/architecture.md#package-structure) and [local verification](docs/guides/local-verification.md).

## Current environment

- Docker Compose project: `agent-development`; service/container: `commander` / `agent-dev-commander`.
- Node 22 base image, Codex CLI 0.174.0, Desktop Commander 0.3.4, Python 3.11 in the current Debian base. See Dockerfile for versions. Merged PR #6 provisions pytest 9.2.0 and Ruff 0.17.0 in `/opt/commander-venv` and puts that environment on PATH. Existing containers need a rebuild/recreate to receive this toolchain.
- Named `agent-dev-workspace` volume at `/workspace`; `agent-dev-codex-state` at `/home/node/.codex`. The entrypoint clones the configured repository only if absent and preserves existing checkout/branch otherwise. Never delete these volumes to resolve an ordinary task conflict.
- Current Compose defaults to `builacviet/agent-workflow`, branch `main`, and read-only skill mounts configured with `CODEX_SKILLS_DIR`. The example path is host-specific; do not commit secrets.

## Commander Monitor and dispatch-state volume

Before running Compose with the new external registry volume, follow the
[Commander Monitor migration guide](docs/guides/commander-monitor.md).
Existing installations must preserve the old registry before recreation.
The read-only monitor is available at http://127.0.0.1:8765 on the Docker host.

## Operator setup (existing configuration)

Provide the GitHub/Notion credential files referenced by Compose under the ignored `credentials/` directory and the configured GitHub App PEM. Do not share their contents. Use the dedicated Coder integration, not a personal token. Prepare the read-only `github-coder` and `notion-agent` skill mounts. Create an untracked local `.env` and set `CODEX_SKILLS_DIR` to the directory containing both skill folders. For example, `CODEX_SKILLS_DIR=D:/WORK/Project/Codex-Skills`. Validate with `docker compose config --quiet` before starting. Build the image when needed with `docker compose build`, then start the environment with `docker compose up -d`. After initialization, Desktop Commander Remote starts automatically; follow its pairing instructions explicitly on first use, and connect Codex through its supported login flow inside the container. Inspect startup with `docker compose logs commander`, taking care not to share pairing links or credentials. Remote reuses its saved session by default. The `agent-dev-commander-state` volume stores device pairing state at `/home/node/.desktop-commander-device`; preserve it along with the existing workspace and Codex state volumes. Before first deployment of this volume on an existing installation, migrate the device directory from the old container under operator control, preserving ownership and modes, without printing its contents. Stop the old container only after confirming it is idle; confirm the destination and a separate rollback volume are empty. Use `docker cp -a` archive streams to copy the device directory to both volumes without creating host files, then compare content hashes, ownership and mode privately. Retain the stopped original container until those comparisons pass and retain the protected rollback volume through verification. If copying or verification fails, leave the original container intact and restart it; do not recreate it. Obtain operator confirmation before migration or recreation. A newly created empty volume is owned by root and must be initialized for the non-root `node` user before starting Remote; verify ownership and write access. For a fresh installation, prepare an empty mode-700 device directory owned by node (UID/GID 1000) in a temporary container based on the built image, then use an ownership-preserving `docker cp -a` archive stream into the empty mounted volume. Verify UID/GID, mode and write access before starting Compose; do not replace a populated volume. Do not delete persistent volumes to recover pairing. Protect persisted OAuth state and pairing authorization. Do not print expanded Compose config containing secrets.

## Security and governance

The container uses a nonroot user, cap_drop ALL, no-new-privileges, and a custom seccomp profile. The current mounted Coder credentials are not a proven isolation boundary against processes in this container. Do not mount a Docker socket, use privileged mode, run unapproved live effects, or claim complete sandboxing. See [AGENTS.md](AGENTS.md), [engineering standards](docs/conventions/engineering-standards.md), and the [handoff template](docs/templates/handoff.md).

CI runs shell/JSON and synthetic Compose checks, plus a credential-free image smoke on hosted runners. This does not prove actual host bind paths, OAuth pairing, live credentials, an independent verification runner or future orchestration work. The workflow never starts the normal credentialed stack. Required branch checks and native review enforcement are separate Owner-controlled settings.

## Test fixture environment

For Agent Workflow tests that read synthetic secret files, choose a pytest temporary base with no .git directory in any ancestor, or use the ordinary development container. The secret-file guard rejects paths beneath a Git checkout, including one exposed at `/tmp/.git`. Do not change the guard or sandbox permissions to accommodate fixtures.

## DEVELOPMENT route evidence

Follow [Commander dispatch](docs/guides/commander-dispatch.md). Historical Codex CLI 0.161.0 evidence: the existing GitHub Coder Skill succeeded first with interactive native approvals, then with the official Codex Auto-review reviewer in a separately authorized non-interactive resume (Agent Workflow [PR #193](https://github.com/builacviet/agent-workflow/pull/193), HEAD `74fce3058b5901c25ee2fc5486feb8804a0ec945`). Both hosted CI events passed and the Coder handoff completed. Commander [PR #7](https://github.com/builacviet/agent-dev-commander/pull/7) was closed without merge; the experimental snapshot/publisher design is not part of main. Codex CLI 0.174.0 evidence from Commander PRs #27–28 and subsequent task runs is described in the [dispatch runbook](docs/guides/commander-dispatch.md#3-native-approval-and-the-verified-publication-route). Reuse the existing skill. Auto-review evaluates requests, may deny them, and does not replace Owner task authority or prove production isolation.

## Rebuild an existing deployment after PR #6

For deployments predating the dispatch-state volume, first follow the monitor migration guide above. Run from the Docker host in the Commander repository checkout, after verifying that all Codex turns have stopped, local main is clean and current, and the three existing named volumes and mount destinations match Compose. Preserve `agent-dev-workspace`, `agent-dev-codex-state`, `agent-dev-commander-state`, and `agent-dev-commander-dispatch-state`; never use `down -v`, volume pruning, or reset worktrees. Retain the previous image for rollback. If the device-state volume is not already correctly mounted and populated, stop and follow the migration procedure above instead of recreating blindly.

```bash
docker compose config --quiet
docker compose build commander
docker compose up -d --no-deps --force-recreate commander
docker compose ps
docker compose exec -T commander /opt/commander-venv/bin/python -m pytest --version
docker compose exec -T commander /opt/commander-venv/bin/python -m ruff --version
```

Check each command succeeds before continuing. Verify nonroot startup, original volume identities, existing worktrees/session logs and Remote device pairing after recreation. Do not expose credentials or pairing output. Repository-specific dependencies still belong in separate project environments; the shared tools are not a substitute for installing those dependencies. If verification fails, stop dispatch and reconcile/roll back from the host using the retained image and unchanged volumes.
