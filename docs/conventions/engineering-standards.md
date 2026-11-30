# Commander engineering standards

## Current baseline

Python 3.11+; Node 22 image for Codex CLI and Desktop Commander. Existing container initializes a Git checkout only when absent and preserves it across restarts. Merged PR #6 provisions pytest 9.2.0 and Ruff 0.17.0 in `/opt/commander-venv`; redeploy existing containers to obtain them. The operator-driven Remote/Codex route has verified real non-interactive publication using the existing Coder Skill and native Auto-review in an approved invocation (Agent Workflow PR #193). This repository is DEVELOPMENT infrastructure, not the product runtime. Do not add product database, QC, runtime agents or a scheduler LLM.

## Structure and responsibilities

Use KISS/YAGNI/DRY. Add feature-local modules when implemented, not empty folders. For the future Python orchestrator: interfaces own CLI/service entrypoints and request/response; composition constructs and injects dependencies and manages scopes; application owns typed commands/results and orchestration; infrastructure implements process, GitHub/Notion and durable-state adapters. Add a pure domain model only for real lifecycle invariants. Application must not import concrete infrastructure or provider SDKs. Use explicit types and immutable DTOs where useful; validate prerequisites before I/O. Keep constants, type aliases, validators and ports with their owning feature. Avoid technology names in application contracts and generic utils.

## Execution and recovery

Bind each task to approved repository, base SHA, task ID, branch/worktree, actor, explicit model/effort and scope. Run one task at a time initially. Record transitions and evidence durably using atomic writes and a single writer; on restart reconcile before further effects. Proposed lifecycle: ASSIGNED → IMPLEMENTING → VERIFYING → CI_PENDING → READY_FOR_TL_REVIEW or BLOCKED. Design the concrete state schema, locking and failure transitions in the orchestrator task; this is not an implemented state machine. Never infer approval or successful CI from text. Exact commit and merge-ref evidence, no stale evidence, no blind retries of ambiguous mutations. No automatic merge. Prefer deterministic polling over additional services or LLMs.

## Isolation and external effects

Keep Coder, verification and publication trust boundaries explicit. Credentials and OAuth state are operator-owned; no tokens, PEM, DSN, real config or secrets in source, logs, fixtures or handoffs. Use least privilege and distinct Coder/TL identities; verify actual actor and repository scope. Never mount the Docker socket or grant privileged mode; do not use the shared workspace as a security boundary. Current read-only skill mounts, nonroot user, cap_drop ALL and seccomp are defense in depth, not a full sandbox or proof that mounted credentials are inaccessible. New runner isolation must be explicitly designed and verified. No unapproved deployment, network effects, production data access, or policy weakening.

## Verification

Use deterministic unit tests with fake ports/processes and disposable fixtures. Cover invalid input, authorization, stale SHA, concurrency/restart, duplicate effects and failures before publication. Once Python application code exists, configure Ruff lint/format, pytest and full offline gates before implementation publication; do not create vacuous Python checks today. Current CI validates shell syntax, seccomp JSON, Compose rendering with synthetic config and credential-free image build/smoke, including installed tool versions. Provisioning pytest/Ruff in the image does not yet establish hosted Python source quality gates for this repository. Do not run the normal entrypoint or connect real services in CI. Run on push and PR merge ref, record tested SHA and actual job conclusions. Changing a gate requires explicit protected-scope approval and cannot itself establish independent review. Document skipped/unavailable tests honestly. Owner alone merges.
