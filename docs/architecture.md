# Commander architecture

## Purpose

Commander is a small deterministic DEVELOPMENT automation tool, not the Agent Workflow product runtime. Prefer Lightweight Clean Architecture, plain Python 3.11+, explicit dependency injection and minimal indirection. A human should be able to read, debug and change the code without learning a framework.

As built at `c2703a22658292c39d79d51b93d5593fb70ff652`: dispatch and monitor use typed application flows, composition factories and infrastructure adapters. PRs #28, #30–32 extracted these boundaries; #34–41 implemented offline CI handoff, #42 added recorded Monitor lifecycle, #43 relocated runtime source into `app/`, and #44 removed obsolete preflight/test wrappers. PRs #20 and #22 are historical, closed unmerged designs. Merged source and offline tests do not prove deployment, live Automation activation or an integrated pilot.

## Package structure

```text
app/
  commander/
    interfaces/         # CLI, HTTP requests/responses, static frontend
    composition/        # Construct/inject dependencies; resource scopes
    application/        # Use cases, feature-local DTOs, ports and policies
    infrastructure/     # Concrete process, Git, API and state adapters
  scripts/              # Thin dispatch/monitor compatibility entrypoints
  entrypoint.sh         # Container startup
scripts/                # Standalone Docker-host migration tool
tests/
```

Source entrypoints are `app/scripts/codex_dispatch.py` and `app/scripts/commander_monitor.py`; file execution adds `app/` to the import path. Module execution uses `PYTHONPATH=app python -m scripts.codex_dispatch` (or `scripts.commander_monitor`). The image installs the package and launchers under `/opt/commander-monitor`, preserving both file and module invocation there. `pytest.ini` supplies `app` and repository root for tests. The standalone host migration remains `scripts/migrate_dispatch_state.py`.

Dockerfile selects `app/commander/`, the two runtime launchers and `app/entrypoint.sh`. `.dockerignore` excludes private and non-runtime categories; it is not a per-module allowlist. Hosted packaging fixtures verify context and installed inventory. No credentialed stack runs in those checks.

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

`app/scripts/codex_dispatch.py` maps transport to start/resume/status use cases through `composition/dispatch_deps.py`. Assignment preflight uses Git and authorization readers; execution adapters own the private registry and child process. One nonblocking registry lock and then task lock serialize execution; the child inherits them. Outcome persistence precedes their release and optional post-exit work.

Preserve existing CLI flags, exit semantics, authorization matching, native approval route, process identity checks, duplicate prevention, log format, registry paths and restart behavior. Retain thin compatibility launchers where existing installed scripts or runbooks require them. Existing state must remain readable without destructive migration.

### Monitor

The monitor is a read-only HTTP interface over shared queries for execution history, invocation details, telemetry and activity. Reuse the dispatcher state reader and application interpretation rules rather than importing the dispatch entrypoint or duplicating them.

`composition/monitor_deps.py` injects `BoundedMonitorReader` into history/detail queries. HTTP and application queries remain synchronous; the history adapter batches at most four independent record reads with a temporary four-worker pool, including queued work, then rechecks inventories to avoid treating a superseded record as latest. This is bounded read concurrency, not parallel task execution.

Lifecycle data is a validated local `ci-handoff-observation.json` sibling, bound to the invocation. It is recorded observation, never a fresh GitHub/Notion query or independent local-check verdict. Missing, invalid or superseded evidence leaves status unknown or requiring reconciliation. Required-job details, CI wait timing, local checks, TL review and Owner merge remain unknown when absent; see the [Monitor guide](guides/commander-monitor.md).

Keep Python HTTPServer and same-origin JSON endpoints GET /api/history and GET /api/run. Serve static index.html, monitor.js and monitor.css from an explicit bounded asset set under app/commander/interfaces/monitor/static/. The browser renders JSON and retains current refresh behavior. No template engine, frontend framework, Node build or extra service.

Preserve response shapes, activity/event views, bounded reads, safe text rendering, loopback exposure, Host/Origin checks, cache policy and content security protections. External scripts/styles must retain equally restrictive CSP and no untrusted path resolution. Do not broaden network access or add write endpoints.

### CI handoff

Application owns the handoff use case, evidence rules, bounded polling and reconciliation. Infrastructure reads PR, CI and task evidence, performs narrowly authorized effects and persists the handoff journal. Keep GitHub and Notion adapters separate; do not mix HTTP, credentials, process inspection, polling and business decisions in one module.

### Conditional Automation and manual fallback

The merged `application/ci_handoff/` implements typed eligibility, CI decisions, bounded polling, post-exit observation and serialized effects. Infrastructure owns GitHub/Notion transport, authenticated identity, job-log provenance, invocation readers and journals. `composition/ci_handoff_deps.py` constructs dependencies from explicit trusted inputs; it does not read secrets or activate from environment settings. Both factories return `None` without the required inputs/opt-in. The normal dispatch CLI calls `execution_dependencies()` without `post_exit`, so the hook is disabled by default. There is no active scheduler or automatic resume.

When separately authorized and injected, post-exit work runs after Codex exits, outcome is persisted and execution locks are released. Eligibility binds the exact approved task/revision, repository/base, branch, invocation/session, completed result, PR/HEAD and authenticated Coder publication. Exit zero or PR text alone cannot authorize it. The source adapter requires exactly one matching versioned Coder receipt in a verified Coder Conversation comment. The receipt is an **authenticated declaration**, not independent local PASS, command execution proof or TL acceptance. Its producer contract is defined in [handoff_source.py](../app/commander/infrastructure/ci_handoff/handoff_source.py); Coder skill synchronization and live credential/authority isolation remain prerequisites outside this documentation task. It is not an added manual handoff field or gate.

`PollHandoff` defaults to 30-second intervals, a maximum 1,800-second overall deadline, at most 15 seconds per evidence read and three consecutive transient read failures. It sleeps without execution/global locks; pending/timeout/interruption cannot become success. CI requirements are canonical in [verification](conventions/engineering-standards.md#verification). Missing, stale, ambiguous or changed evidence requires pending/reconciliation, not PASS.

For proved terminal CI PASS/FAIL, `CompleteHandoff` rereads eligibility before effects and uses short nonblocking registry → task lock scopes. Under separate authorization, PASS first transitions the GitHub PR from Draft to Ready, or adopts an already-ready PR without repeating the mutation; FAIL does not change Draft/Ready state. It journals intent and verified completion for that PASS-only Ready step, then the GitHub notice, task state (Review on PASS, Blocked on FAIL) and Notion routing, in that order. Each step rechecks current eligibility and prior effects, and Ready is verified by read-back or reconciled before proceeding. Observation and effect journals are separate private atomic records. Restart/re-entry rereads current evidence and reconciles uncertain effects; it never blindly replays them. PASS routes to independent TL review, never approval or merge. Automation has separate pinned identities and cannot use Coder/TL/Owner credentials, change scope, approve, merge or auto-resume.

Live activation and the integrated pilot remain NOT VERIFIED. Environment filtering and read-only mounts do not isolate credentials under the same UID. Until separately approved activation, use the [manual Coder handoff](roles/coder.md#finish-and-hand-off), independent TL review and Owner-only merge. Monitor live operational evidence also remains pending; offline coverage is not deployment proof.

## Merged increments and remaining work

| Task | Boundary |
| --- | --- |
| COMMANDER-ARCH-01 | Design and engineering/agent rules, documentation only. |
| COMMANDER-CLEAN-01A/B/C | Merged typed status/telemetry, assignment preflight and start/resume execution. |
| COMMANDER-CLEAN-02 | Merged read-only monitor queries and static frontend/API separation. |
| PERF-05A–F3 / PERF-05-MONITOR | Merged offline handoff and recorded lifecycle; live activation/integrated pilot and Monitor operational evidence pending. |
| COMMANDER-PACKAGING-01 / COMMANDER-CLEAN-03 | Merged `app/` runtime relocation, category exclusions and obsolete-wrapper removal. |

Keep scripts/migrate_dispatch_state.py as a standalone Docker-host migration tool. It is not a Commander runtime use case.

Retain contracts until replacements are explicitly approved and regression-tested. Packaging includes only required modules/assets and preserves Dockerfile runtime selection and category-based context exclusions; never include credentials. Each increment needs its own approved scope, full applicable verification and independent review. Do not change unrelated workflows, governance, security policy or product code under a refactor task.

See [Engineering standards](conventions/engineering-standards.md).
