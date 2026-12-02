# Commander Mini Monitor (development only)

Run from the repository root, as the same local operator who owns the
dispatcher state:

```sh
python -m scripts.commander_monitor
```

Open http://127.0.0.1:8765 on that same host. Use Ctrl+C to stop the
monitor. The listener is IPv4 loopback only. Do not publish it to a LAN
or Internet or mount credentials into a monitor service.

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
records. The same local OS user remains a trusted boundary. The dashboard
has no multi-user authentication and is not a production service.

The registry currently lives in the dispatcher's home directory and may
be lost on container recreation. Durable state migration and any
container-to-host access are separate deployment tasks. This change does
not recreate containers, change mounts, port mappings, CI or dependencies.
