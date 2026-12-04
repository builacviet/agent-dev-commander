# Commander architecture

## Purpose

Commander is a small deterministic DEVELOPMENT automation tool, not the Agent Workflow product runtime. Prefer Lightweight Clean Architecture, plain Python 3.11+, explicit dependency injection and minimal indirection. A human should be able to read, debug and change the code without learning a framework.

This is the target architecture, not a claim that the existing scripts already conform. On the current merged baseline, dispatch and monitor remain script-based. Dispatcher PR #22 was closed unmerged; CI handoff PR #20 is not merged. Establish current behavior from the actual approved source revision. Migrate in approved, independently verified increments.

## Package structure

```text
commander/
  interfaces/           # CLI, HTTP requests/responses, static frontend
  composition/          # Construct/inject dependencies; resource scopes
  application/          # Use cases, feature-local DTOs, ports and policies
  infrastructure/       # Concrete process, Git, API and state adapters
scripts/                # Standalone host tools and necessary compatibility launchers
tests/
```

Use descriptive feature modules such as dispatch, monitor, telemetry and ci_handoff. Group related small types and functions; split by responsibility rather than line count. Add subpackages only when needed. No empty domain layer, generic repository, DI framework, service locator or database. A separate pure domain layer requires real domain invariants and a separate design decision.

## Dependencies and responsibilities

| Layer | Owns | Allowed project dependencies |
| --- | --- | --- |
| Interfaces | Transport parsing, request/response mapping, use case invocation | Application, composition |
| Composition | Dependency construction, injection and resource lifetime | Application, infrastructure |
| Application | Use cases, typed input/output, ports and lifecycle decisions | Application modules only |
| Infrastructure | Process, filesystem, locks, Git and provider API I/O | Application contracts, infrastructure modules |

Interfaces do not import infrastructure. Composition does not execute use cases, make business decisions or map transport responses. Infrastructure must not import interfaces or composition. Application never imports concrete adapters, provider SDKs, transport objects or concrete persistence/locking primitives. Do not import an entrypoint to reuse a helper. No circular imports.

An interface parses input, obtains an injected use case from composition, invokes it and formats the result. Composition owns resource scopes; the use case controls orchestration.

Illustrative example, not a requirement to create these exact classes:

```python
class DispatchUseCase:
    def __init__(self, runner: IRunner, state: IDispatchState):
        self.runner = runner
        self.state = state

    def execute(self, request: DispatchRequest) -> DispatchResult: ...
```

Keep each use case cohesive around one meaningful operation (such as start, resume or status). Share small policies only when they have a clear responsibility. Define genuine I/O ports near the consuming feature. Ports describe application needs, not technology. Use a Protocol only at an actual substitution boundary. Keep pure policies as functions where clearer. Prefer immutable typed dataclasses for boundary data and plain collections for local data. Do not pass argparse namespaces, HTTP responses, raw provider payloads, untyped persistence records or storage layout details through application contracts. Persisted filenames, JSON serialization, filesystem operations and process/lock primitives belong in adapters. Application expresses lifecycle decisions through typed feature-local evidence and semantic operations. Preserve wire/storage formats at adapter and interface boundaries; do not create a generic repository or a port for every operation.

## Feature boundaries

### Dispatcher

The interface owns CLI arguments, request/result mapping, exit codes and display. Application owns authorization and assignment decisions, start/resume/status use cases, process lifecycle and telemetry policies. Infrastructure owns Git checks, process execution/identity, private registry files, atomic writes and lock implementation. Composition assembles dependencies without duplicating the lifecycle.

Preserve existing CLI flags, exit semantics, authorization matching, native approval route, process identity checks, duplicate prevention, log format, registry paths and restart behavior. Retain thin compatibility launchers where existing installed scripts or runbooks require them. Existing state must remain readable without destructive migration.

### Monitor

The monitor is a read-only HTTP interface over shared queries for execution history, invocation details, telemetry and activity. Reuse the dispatcher state reader and application interpretation rules rather than importing the dispatch entrypoint or duplicating them.

Keep Python HTTPServer and same-origin JSON endpoints GET /api/history and GET /api/run. Serve static index.html, monitor.js and monitor.css from an explicit bounded asset set under interfaces/monitor/static/. The browser renders JSON and retains current refresh behavior. No template engine, frontend framework, Node build or extra service.

Preserve response shapes, activity/event views, bounded reads, safe text rendering, loopback exposure, Host/Origin checks, cache policy and content security protections. External scripts/styles must retain equally restrictive CSP and no untrusted path resolution. Do not broaden network access or add write endpoints.

### CI handoff

Application owns the handoff use case, evidence rules, bounded polling and reconciliation. Infrastructure reads PR, CI and task evidence, performs narrowly authorized effects and persists the handoff journal. Keep GitHub and Notion adapters separate; do not mix HTTP, credentials, process inspection, polling and business decisions in one module.

Codex performs local verification, records publication evidence, publishes its Draft PR and exits. Exit code zero alone is not proof of publication. After exit, Python observes CI without holding a Codex turn open. Establish the authorized task, invocation, PR and exact HEAD from verified evidence; a new PR number cannot be assumed to exist at dispatch time.

Poll at a bounded interval (initial proposal: 30 seconds) with a finite overall deadline and bounded individual API requests. Pending results cause no external mutation. Release execution/global locks before waiting or sleeping. Acquire only the appropriate short-lived protection for checks and serialized effects. Preserve recoverable pending state on timeout/interruption; reconcile durable state before repeating effects. No new scheduler service or LLM.

For Commander, verify the current exact PR HEAD, current target base and actual synthetic PR merge-ref tested SHA for both required jobs (Commander checks and Commander image smoke). Reject stale HEAD/base or missing, pending or failed jobs. PR-only CI runs on opened, reopened and synchronize, including Draft PRs; branch-only pushes, Ready transitions and main merges do not trigger it. Publish the authorized Draft PR after local verification without waiting for CI; missing or unsuccessful CI blocks readiness and merge, not initial Draft publication or authorized correction pushes. Preserve Owner-confirmed strict main base freshness; do not change repository rules. Agent Workflow retains its separate active push-based policy until an approved migration. During transition, the current BASE policy governs the policy-changing candidate; any push runs it generates are transition evidence. Post-merge activation requires verified main and an approved subsequent task/pilot; do not infer absence of duplicate runs before activation. Do not substitute a green badge, stale run or Actions head metadata. Recheck authorization, invocation, PR/HEAD and task eligibility before each external write. PASS routes to independent TL review; proved FAIL routes to a blocker. Missing, ambiguous or changed evidence never becomes success. Record intent and verify each effect; never blindly replay uncertain writes.

Automation uses its own verified identities, not Coder/TL/Owner credentials. CI handoff does not approve, merge, auto-resume or change task scope. Live activation, credential isolation and real external effects require separate approval. Environment filtering and read-only mounts do not isolate credentials under the same UID.

## Incremental migration

| Task | Boundary |
| --- | --- |
| COMMANDER-ARCH-01 | Design and engineering/agent rules, documentation only. |
| COMMANDER-CLEAN-01 | Dispatcher and shared state/telemetry foundation; preserve monitor compatibility. |
| COMMANDER-CLEAN-02 | Read-only monitor and static frontend/API separation. |
| PERF-05 | Reconcile the existing CI handoff draft with the new architecture; implement bounded polling and verify lifecycle and separately gated pilot. |

Keep scripts/migrate_dispatch_state.py as a standalone Docker-host migration tool. It is not a Commander runtime use case.

Retain contracts until replacements are explicitly approved and regression-tested. Packaging includes only required modules/assets and preserves the explicit Docker build-context allowlist; never include credentials. Each increment needs its own approved scope, full applicable verification and independent review. Do not change unrelated workflows, governance, security policy or product code under a refactor task.

See [Engineering standards](conventions/engineering-standards.md).
