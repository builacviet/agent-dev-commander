# Commander Mini Monitor (development only)

The Compose service starts the read-only monitor in the Commander container
alongside Desktop Commander Remote. Open http://127.0.0.1:8765 on the Docker
host. The monitor is best effort: a monitor failure does not stop Remote;
container shutdown removes both processes. No new dependencies or database.

For a standalone local run from the repository root, as the registry owner:

```sh
python -m scripts.commander_monitor
```

The standalone listener is IPv4 loopback only. Compose explicitly binds
inside the container and publishes only host loopback port 8765. Use Docker
Engine 28+ with the default isolated Compose bridge; do not attach untrusted
containers or publish to a LAN/Internet. Host/Origin validation is not
authentication against a Docker network peer. The local Docker host and
same OS user remain trusted. Do not share the port via a proxy or tunnel.

The page polls every two seconds and lists up to 200 invocation records.
Select a task/run to see duration, exit evidence, per-turn token usage,
tool-start counts and the latest 150 structured events. It does not
display raw prompts, command lines, model messages, tool output, stderr
or final text. The latest 2 MiB of an event stream is read; if incomplete
or truncated, counts are partial and token totals unknown. An active
process is a local PID/start-time observation, not dispatcher admission
or proof of completion. Stopped records require independent reconciliation
and Git/CI evidence. Token usage is not subscription quota.

The monitor reads the existing private dispatcher registry; it does not
change the registry, acquire dispatcher locks, start commands or write
records. The dashboard has no multi-user authentication and is not a
production service. Its environment is stripped at startup, but same-user
credential mounts are not an isolation boundary.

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
