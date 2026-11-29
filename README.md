# Agent Dev Commander

Independent development environment for Tech Lead planning and Codex implementation. It is not the Agent Workflow product runtime. The current repository contains the container environment only; automated task orchestration, scheduling, isolated verification and recovery are planned, not implemented.

## Current environment

- Docker Compose project: `agent-development`; service/container: `commander` / `agent-dev-commander`.
- Node 22 base image, Codex CLI 0.161.0, Desktop Commander 0.3.4, Python 3.11 in the current Debian base. See Dockerfile for versions.
- Named `agent-dev-workspace` volume at `/workspace`; `agent-dev-codex-state` at `/home/node/.codex`. The entrypoint clones the configured repository only if absent and preserves existing checkout/branch otherwise. Never delete these volumes to resolve an ordinary task conflict.
- Current Compose defaults to `builacviet/agent-workflow`, branch `main`, and Windows host-specific read-only skill paths. Portability and `.env.example` are deferred; edit only operator-approved local paths, do not commit secrets.

## Operator setup (existing configuration)

Provide the GitHub/Notion credential files referenced by Compose under the ignored `credentials/` directory and the configured GitHub App PEM. Do not share their contents. Use the dedicated Coder integration, not a personal token. Prepare the read-only `github-coder` and `notion-agent` skill mounts. Validate with `docker compose config --quiet` before starting. To build/start the existing environment, use `docker compose up -d --build`; connect Codex through its supported login flow inside the container and pair Desktop Commander with `docker compose exec commander desktop-commander remote`. Protect persisted OAuth state and pairing authorization. Do not print expanded Compose config containing secrets.

## Security and governance

The container uses a nonroot user, cap_drop ALL, no-new-privileges, and a custom seccomp profile. The current mounted Coder credentials are not a proven isolation boundary against processes in this container. Do not mount a Docker socket, use privileged mode, run unapproved live effects, or claim complete sandboxing. See [AGENTS.md](AGENTS.md), [engineering standards](docs/conventions/engineering-standards.md), and the [handoff template](docs/templates/handoff.md).

CI runs shell/JSON and synthetic Compose checks, plus a credential-free image smoke on hosted runners. This does not prove actual host bind paths, OAuth pairing, live credentials, an independent verification runner or future orchestration work. The workflow never starts the normal credentialed stack. Required branch checks and native review enforcement are separate Owner-controlled settings.
