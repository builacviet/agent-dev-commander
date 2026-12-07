# Commander Mini Monitor (development only)

The Compose service starts the read-only monitor in the Commander container
alongside Desktop Commander Remote. Open http://127.0.0.1:8765 on the Docker
host. The monitor is best effort: a monitor failure does not stop Remote;
container shutdown removes both processes. No new dependencies or database.

For a standalone local run from the repository root, as the registry owner:

```sh
PYTHONPATH=app python -m scripts.commander_monitor
```

The source file entrypoint also works as `python app/scripts/commander_monitor.py`. The image installs both launchers under `/opt/commander-monitor/scripts` and static assets under `/opt/commander-monitor/commander/interfaces/monitor/static`; installed module execution runs from `/opt/commander-monitor`.

The standalone listener is IPv4 loopback only. Compose explicitly binds
inside the container and publishes only host loopback port 8765. Use Docker
Engine 28+ with the default isolated Compose bridge; do not attach untrusted
containers or publish to a LAN/Internet. Host/Origin validation is not
authentication against a Docker network peer. The local Docker host and
same OS user remain trusted. Do not share the port via a proxy or tunnel.

The page polls every two seconds and lists up to 200 invocation records.
Select a task/run to see duration, exit evidence, per-turn token usage,
tool-start counts and terminal-style **Activity** (default) or the original
**Events** view. Activity includes user-facing agent messages, commands,
aggregated command output, exit codes, file changes when available and
the final message. Command snapshots are grouped by item identity. New
entries follow the bottom only if the operator was already there; switching
runs or views follows the newest entries.

The lifecycle panel displays **recorded local observation** from the invocation-bound `ci-handoff-observation.json`, including recorded CI outcome/handoff, timestamp and bound PR/HEAD when valid. It never fetches fresh GitHub/Notion state or establishes independent local PASS, TL acceptance or Owner merge. Without evidence those fields remain Unknown; required-job detail, last-poll time and CI wait duration are not inferred. Invalid, conflicting or superseded observations require reconciliation and cannot leave an older PASS as latest. An in-flight invocation takes precedence over recorded lifecycle evidence. Default dispatch does not inject Automation, so absence of an observation is expected; see [conditional Automation](../architecture.md#conditional-automation-and-manual-fallback). Monitor live verification remains pending independently of offline tests.

History uses a temporary pool to read at most four records at a time, including queued work, then rechecks inventories. HTTP/application execution stays synchronous. This bounded read concurrency does not admit concurrent dispatches or write state.

The latest 2 MiB of the event stream and up to 150 display entries are used;
individual text fields are bounded (8,000 characters, commands 2,000).
The final file is read only for a stopped run, using the same private-file
checks. A partial event stream means counts are partial and token totals
unknown. This is not a full terminal stream: only output written by Codex
into its structured events is available. Long content is explicitly
truncated. The default API response remains event summaries only; the
Activity UI requests the additional fields explicitly.

Basic masking covers common token/key formats, but arbitrary command output
or messages can still contain sensitive data. Treat the display as private
local log access; never share screenshots or expose the service to untrusted
peers. The monitor does not read prompt files, reasoning, arbitrary MCP
arguments/results, raw stderr, environment or credential files. All log
text is rendered as text, never as HTML. An active
process is a local PID/start-time observation, not dispatcher admission
or proof of completion. Stopped records require independent reconciliation
and Git/CI evidence. Token usage is not subscription quota.

The monitor reads the existing private dispatcher registry; it does not
change the registry, acquire dispatcher locks, start commands or write
records. The dashboard has no multi-user authentication and is not a
production service. Its environment is stripped at startup, but same-user
credential mounts are not an isolation boundary.

## Troubleshooting CSP/SRI errors on Windows

If the browser reports that `/monitor.js` failed its integrity check or was
blocked by Content Security Policy, check the checked-out bytes before
changing browser settings. The HTML pins an SRI SHA-256 for `monitor.js`,
while the server computes its CSP hash from the JavaScript bytes it reads. A
Windows checkout that converts the script from LF to CRLF changes those bytes,
so the pinned SRI value no longer matches. Browser caching can keep an older
response or page in use, but it does not fix a mismatch in the current files.

From the repository root in PowerShell, normalize only the monitor script to
UTF-8 without a byte-order mark and LF line endings:

```powershell
$path = 'app/commander/interfaces/monitor/static/monitor.js'
$fullPath = (Resolve-Path $path).Path
$text = [System.IO.File]::ReadAllText($fullPath)
$lfText = $text -replace "`r`n|`r|`n", "`n"
$utf8NoBom = [System.Text.UTF8Encoding]::new($false)
[System.IO.File]::WriteAllText($fullPath, $lfText, $utf8NoBom)
git ls-files --eol -- $path
```

In the `git ls-files --eol` output, confirm the script is reported as
`i/lf` (index) and `w/lf` (working tree). If it still shows `w/crlf`, repeat
the normalization and check again. The repository version is authoritative;
do not edit the CSP policy or pinned SRI value to accommodate converted line
endings.

When the working-tree file is LF but the running monitor still reports the
error, rebuild and recreate the Commander service so it serves the corrected
asset, then refresh the page:

```powershell
docker compose build commander
docker compose up -d --no-deps --force-recreate commander
curl.exe --fail http://127.0.0.1:8765/
```

Recreation restarts the service. Follow the repository's approved host
procedure and preserve the existing workspace, Codex, Remote pairing and
dispatch-state volumes; never reset or delete them to clear an asset error.
After the response succeeds, hard-refresh the monitor page (Ctrl+F5) and
inspect the browser console again. If the reported hashes still disagree,
record the exact error and stop for reconciliation rather than weakening
CSP/SRI. No commit is needed when normalization leaves the tracked content
unchanged.

## First deployment: preserve existing registry

The external named volume `agent-dev-commander-dispatch-state` mounts at the
unchanged path `/home/node/.local/state/commander-dispatch`. It is intentionally
external so Compose refuses a missing volume and does not delete it with
`down -v`. Never delete or prune it. Do not run recreate before migration.
The image seeds the mount with mode 0700, UID/GID 1000 and an empty marker.

For an **existing installation**, run from the updated Commander checkout on
the Docker host, with Python 3.11+ and Docker CLI available:

1. Pause dispatch. Reconcile every active/ambiguous invocation with the TL;
   verify the registry lock is idle and no Coder turn is running. Keep the
   existing workspace, Codex and Remote pairing volumes. Preserve the old
   image for rollback. Build without recreating the running container:

   ```sh
   docker tag agent-dev-commander:0.1.0 agent-dev-commander:pre-monitor-deploy
   docker compose build commander
   ```

2. Stop the original container (do not remove it). Keep dispatch paused.

   ```sh
   docker stop agent-dev-commander
   ```

3. Transfer the stopped registry and verify every file digest, owner and
   mode. The helper creates or reuses only an empty external volume, runs
   as nonroot without network or mounted credentials, and does not print
   raw archive contents. It refuses a running original, unsafe archives,
   populated destinations, mismatches and archives over 256 MiB.

   ```sh
   python scripts/migrate_dispatch_state.py --confirm-stopped
   ```

   If any step fails, **do not recreate**. Keep the original container and
   both registries intact. Restart the original with `docker start
   agent-dev-commander` only after reconciling the failure. Never blindly
   retry into a partially populated volume. Larger archives need a separate
   verified migration procedure.

4. Only after the helper prints its verified success, validate and recreate:

   ```sh
   docker compose config --quiet
   docker compose up -d --no-deps --force-recreate commander
   docker compose ps
   ```

5. Verify the registry mount and private ownership, previous task status,
   Remote pairing, and the loopback HTTP response. For example:

   ```sh
   docker compose exec -T commander stat -c '%u:%g:%a' /home/node/.local/state/commander-dispatch
   docker compose exec -T -w /opt/commander-monitor commander python -m scripts.commander_monitor --help
   curl --fail http://127.0.0.1:8765/
   ```

   In Windows PowerShell, use `curl.exe --fail http://127.0.0.1:8765/`
   instead of the PowerShell curl alias.

   Expect mode/owner `1000:1000:700`; open the page and compare history with
   previous dispatcher status. Do not resume dispatch until reconciliation
   and all checks succeed. If recreation fails, preserve the external volume,
   retained image, and prior workspace/Codex/Remote volumes; no volume reset.

For a **fresh installation only**, with no existing registry to preserve,
create the external volume before Compose startup:

```sh
docker volume create agent-dev-commander-dispatch-state
docker compose build commander
docker compose up -d
```

Existing users must use the migration procedure instead. Never use an empty
volume to bypass dispatcher duplicate-prevention state.


## Subsequent image updates

Once the external registry volume is populated, no migration is needed for
a monitor-only update. On the Docker host, pause dispatch, verify idle state,
pull the approved main revision, preserve the previous image tag, build and
recreate the Commander service using the existing volume. Verify registry
ownership, history, pairing and both log views before resuming dispatch.
