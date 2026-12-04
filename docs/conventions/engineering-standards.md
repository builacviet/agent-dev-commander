# Commander engineering standards

## Current baseline

Python 3.11+; Node 22 image for Codex CLI and Desktop Commander. Existing container initializes a Git checkout only when absent and preserves it across restarts. Merged PR #6 provisions pytest 9.2.0 and Ruff 0.17.0 in `/opt/commander-venv`; redeploy existing containers to obtain them. The operator-driven Remote/Codex route has verified real non-interactive publication using the existing Coder Skill and native Auto-review in an approved invocation (Agent Workflow PR #193). This repository is DEVELOPMENT infrastructure, not the product runtime. Do not add product database, QC, runtime agents or a scheduler LLM.

## Structure and responsibilities

[Commander architecture](../architecture.md) is the canonical target and dependency contract. Adopt it within explicitly approved increments; existing scripts are transitional, not precedent for mixed-responsibility modules.

- Prefer cohesive feature-local modules, readable names, explicit inputs/outputs and straightforward control flow. Split by responsibility rather than arbitrary line limits.
- Use typed request/result DTOs and explicit constructor injection where useful. Name genuine I/O ports with I-prefixed Protocol names (e.g. IDispatchState); use descriptive names for concrete adapters. Do not create ports for every pure function or generic base classes.
- Use cases perform orchestration and application validation. Interfaces parse transport input and map responses. Composition builds and injects dependencies; it does not invoke use cases. Adapters translate external data into application contracts and do not decide task eligibility.
- Use meaningful feature-level exceptions for invalid state, rejected authorization or required reconciliation. Translate provider/filesystem/process exceptions at adapter boundaries with sanitized context. Interfaces map expected failures to existing exit/HTTP contracts. Do not silently swallow errors or return ambiguous success.
- Read configuration at composition or adapter construction; inject validated typed settings where needed. Keep secrets in operator-controlled configuration, never in application DTOs, output or real test fixtures. Prefer existing configuration keys/defaults; new settings need a documented need and approved scope.
- Use English in code, identifiers, comments, docstrings and engineering documentation. Comments explain constraints and non-obvious decisions. Avoid large CLI/HTTP functions implementing entire workflows.

## Maintainable implementation and validation

Follow KISS, YAGNI, DRY and SOLID as practical heuristics, not a requirement to add layers. For new or materially migrated source modules, use a module docstring with `Layer:`, `Responsibility:` and `Dependencies:` before imports. Do not rewrite unrelated legacy files just to add headers. Headers are descriptive, not proof of architecture.

- Use separate cohesive start/resume/status use cases or equivalently clear operation-specific flows; share authorization and reconciliation policies only where they have an actual common responsibility. A class or file split alone does not establish separation.
- Use typed request/result/evidence DTOs and enums where closed sets matter; avoid raw dictionaries at application boundaries, broad optional-field command bags, transport namespaces, raw JSON and filenames in application decisions. Keep compatibility conversion in interfaces/adapters.
- Design ports for the consuming use case's semantic needs. Do not wrap every filesystem/Git/process operation as a generic application-facing port. Keep concrete file paths, persistence format, process arguments, OS primitives and provider translation in adapters. Application owns policy and lifecycle; explicit composition factories only construct/inject dependencies and manage resource scopes, never invoke use cases or map transport results.
- Validate transport shape and bounds in interfaces; validate authorization and prerequisites again at directly callable use-case boundaries before unauthorized effects. Keep domain-specific policies pure where useful without introducing an empty domain layer. Test invalid/malformed input, stale evidence, no unauthorized effects, and compatibility.
- Place helpers by responsibility: feature-local policies, transport parsing in interfaces, concrete I/O in infrastructure. No root `utils/`, `helpers/`, `common/`, empty packages, speculative base classes or DI framework. Split for a demonstrated maintenance benefit, not arbitrary file/line counts.
- For reviewed changes, demonstrate a readable end-to-end flow and ownership map; inspect actual calls, imports, dependency wiring, typed contracts, error paths and regression evidence. Green CI and directory names do not establish maintainability.

## Execution and recovery

Bind each task to approved repository, base SHA, task ID, branch/worktree, actor, explicit model/effort and scope. Run one task at a time initially. Record transitions and evidence durably using atomic writes and a single writer; on restart reconcile before further effects. Proposed lifecycle: ASSIGNED → IMPLEMENTING → VERIFYING → CI_PENDING → READY_FOR_TL_REVIEW or BLOCKED. Design the concrete state schema, locking and failure transitions in the orchestrator task; this is not an implemented state machine. Never infer approval or successful CI from text. Exact commit and merge-ref evidence, no stale evidence, no blind retries of ambiguous mutations. No automatic merge. Prefer deterministic polling over additional services or LLMs.

## Isolation and external effects

Keep Coder, verification and publication trust boundaries explicit. Credentials and OAuth state are operator-owned; no tokens, PEM, DSN, real config or secrets in source, logs, fixtures or handoffs. Use least privilege and distinct Coder/TL identities; verify actual actor and repository scope. Never mount the Docker socket or grant privileged mode; do not use the shared workspace as a security boundary. Current read-only skill mounts, nonroot user, cap_drop ALL and seccomp are defense in depth, not a full sandbox or proof that mounted credentials are inaccessible. New runner isolation must be explicitly designed and verified. No unapproved deployment, network effects, production data access, or policy weakening.

## Verification

Use deterministic unit tests with fake ports/processes, injectable clocks/sleep functions for polling, and disposable fixtures. Test use cases without real provider APIs; test adapters at I/O boundaries; verify CLI/HTTP compatibility and composition wiring. Review actual dependency direction. Test pending-to-terminal polling, timeout, interruption, stale evidence, no sleep under execution/global locks and restart reconciliation for handoff. Cover invalid input, authorization, stale SHA, concurrency/restart, duplicate effects and failures before publication. Run Ruff lint/format, full pytest and applicable shell/JSON checks before implementation publication. Current hosted CI runs Python Ruff/pytest, shell syntax and seccomp JSON checks, Compose rendering with synthetic config, and credential-free image build/smoke including installed tool versions. Preserve these gates. Do not run the normal entrypoint or connect real services in CI. Run on push and PR merge ref, record tested SHA and actual job conclusions. Changing a gate requires explicit protected-scope approval and cannot itself establish independent review. Document skipped/unavailable tests honestly. Owner alone merges.
