"""Local read-only monitor of dispatcher evidence, not workflow completion."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import stat
from dataclasses import asdict
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from commander.application.dispatch.telemetry import summarize_usage
from commander.infrastructure.dispatch.invocation_reader import (
    invocation_evidence,
    process_identity,
)

TASK = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}")
RUN = re.compile(r"run-[0-9]{6}")
EFFORTS = {"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"}
EVENTS = {
    "thread.started",
    "turn.started",
    "item.started",
    "item.updated",
    "item.completed",
    "turn.completed",
    "turn.failed",
    "error",
}
ITEMS = {
    "command_execution",
    "agent_message",
    "reasoning",
    "file_change",
    "mcp_tool_call",
    "web_search",
    "todo_list",
}
LOG_LIMIT = 2 * 1024 * 1024
RECORD_LIMIT = 32 * 1024


def private_dir(path: Path) -> bool:
    try:
        info = path.lstat()
        return (
            path.absolute() == path.resolve()
            and stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.getuid()
            and not info.st_mode & 0o077
        )
    except (OSError, RuntimeError):
        return False


def read_private(path: Path, limit: int, *, tail: bool = False) -> tuple[bytes, bool]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or info.st_nlink != 1
        ):
            raise ValueError("unsafe record")
        truncated = info.st_size > limit
        if truncated and not tail:
            raise ValueError("record too large")
        if truncated:
            stream.seek(info.st_size - limit)
        data = stream.read(limit + 1)
        if len(data) > limit:
            if not tail:
                raise ValueError("record too large")
            data = data[:limit]
            truncated = True
        if tail and info.st_size > limit:
            data = data.partition(b"\n")[2]
        return data, truncated


def record(path: Path) -> dict:
    data, _ = read_private(path, RECORD_LIMIT)
    value = json.loads(data)
    if not isinstance(value, dict):
        raise TypeError("invalid record")
    return value


def timestamp(value: object) -> datetime | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        result = datetime.fromisoformat(value)
        return result.astimezone(UTC) if result.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def metadata(run: Path, task: str) -> dict:
    value = record(run / "invocation.json")
    if value.get("task") != task or value.get("invocation") != run.name:
        raise ValueError("record identity mismatch")
    started = timestamp(value.get("started_at"))
    model, effort = value.get("model"), value.get("effort")
    return {
        "task": task,
        "run": run.name,
        "model": model
        if isinstance(model, str)
        and TASK.fullmatch(model)
        and model.startswith(("gpt-", "o1", "o3", "o4"))
        else "unknown",
        "effort": effort
        if isinstance(effort, str) and effort in EFFORTS
        else "unknown",
        "started_at": started.isoformat() if started else None,
    }


def history(root: Path) -> list[dict]:
    if not private_dir(root):
        return []
    rows = []
    for task in root.iterdir():
        if not TASK.fullmatch(task.name) or not private_dir(task):
            continue
        for run in task.iterdir():
            if not RUN.fullmatch(run.name) or not private_dir(run):
                continue
            try:
                rows.append(metadata(run, task.name))
            except (OSError, ValueError, TypeError, RecursionError):
                continue
    return sorted(rows, key=lambda row: row["started_at"] or "", reverse=True)[:200]


def read_events(run: Path) -> tuple[list[dict], bool]:
    try:
        data, partial = read_private(run / "events.jsonl", LOG_LIMIT, tail=True)
    except (OSError, ValueError):
        return [], True
    if data and not data.endswith(b"\n"):
        partial = True
        data = data.rpartition(b"\n")[0]
    events = []
    for line in data.splitlines():
        try:
            event = json.loads(line)
            if not isinstance(event, dict) or not isinstance(event.get("type"), str):
                raise TypeError("invalid event")
            events.append(event)
        except (ValueError, TypeError, RecursionError):
            partial = True
    return events, partial


def summarize_event(event: dict) -> str:
    kind = event["type"]
    if kind not in EVENTS:
        return "other event"
    item = event.get("item")
    if isinstance(item, dict):
        item_kind = item.get("type")
        if isinstance(item_kind, str) and item_kind in ITEMS:
            kind += " · " + item_kind
            code = item.get("exit_code")
            if type(code) is int and -255 <= code <= 255:
                kind += f" · exit {code}"
    return kind


ACTIVITY_LIMIT = 150
TEXT_LIMIT = 8_000

# Best effort only; arbitrary secrets can still appear in local log text.
SECRET_PATTERNS = (
    re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"
    ),
    re.compile(
        r"\b(?:gh[pousr]_[A-Za-z0-9_]{16,}|github_pat_[A-Za-z0-9_]{16,}|sk-[A-Za-z0-9_-]{16,})\b"
    ),
    re.compile(r"""(?i)\bbearer[ \t]+[^\s'"]+"""),
    re.compile(
        r"""(?i)\b(?:[A-Za-z0-9_]*(?:token|api_key|password|secret|private_key))["']?\s*[:=]\s*(?:"[^"\n]*"|'[^'\n]*'|[^\s,;]+)"""
    ),
)


def display_text(value: object, limit: int = TEXT_LIMIT) -> str:
    if not isinstance(value, str):
        return ""
    for pattern in SECRET_PATTERNS:
        value = pattern.sub("[redacted]", value)
    value = "".join(char for char in value if char.isprintable() or char in "\n\t")
    if len(value) > limit:
        return value[:limit] + "\n… [display truncated]"
    return value


def activity_rows(events: list[dict], final: str = "") -> list[dict]:
    rows = []
    positions = {}
    turn = 0
    for event in events:
        kind = event["type"]
        if kind == "turn.started":
            turn += 1
        item = event.get("item")
        if kind not in {
            "item.started",
            "item.updated",
            "item.completed",
        } or not isinstance(item, dict):
            if kind in {"turn.started", "turn.completed", "turn.failed", "error"}:
                rows.append({"kind": "event", "text": kind})
            continue
        item_kind = item.get("type")
        phase = kind.removeprefix("item.")
        if item_kind == "agent_message":
            row = {"kind": "agent", "text": display_text(item.get("text"))}
        elif item_kind == "command_execution":
            code = item.get("exit_code")
            status = phase
            if type(code) is int and -255 <= code <= 255:
                status += f" · exit {code}"
            row = {
                "kind": "command",
                "text": display_text(item.get("command"), 2_000),
                "output": display_text(item.get("aggregated_output")),
                "status": status,
            }
        elif item_kind == "file_change":
            changes = item.get("changes")
            lines = []
            if isinstance(changes, list):
                for change in changes[:50]:
                    if isinstance(change, dict):
                        path = display_text(change.get("path"), 500)
                        action = change.get("kind")
                        if path:
                            label = (
                                action
                                if action in ("add", "update", "delete")
                                else "change"
                            )
                            lines.append(f"{label}: {path}")
                if len(changes) > 50:
                    lines.append("… [file list truncated]")
            row = {
                "kind": "file",
                "text": display_text("\n".join(lines)),
                "status": phase,
            }
        else:
            # No reasoning, MCP arguments/results or arbitrary event payloads.
            continue
        identity = item.get("id")
        key = (turn, item_kind, identity) if isinstance(identity, str) else None
        if key is not None and key in positions:
            old = rows[positions[key]]
            for field in ("text", "output"):
                if not row.get(field) and old.get(field):
                    row[field] = old[field]
            rows[positions[key]] = row
        elif row.get("text") or row.get("output") or row["kind"] == "command":
            if key is not None:
                positions[key] = len(rows)
            rows.append(row)
    if final:
        last_agent = next(
            (row for row in reversed(rows) if row["kind"] == "agent"), None
        )
        if last_agent is not None and last_agent["text"].strip() == final.strip():
            last_agent["kind"] = "final"
        else:
            rows.append({"kind": "final", "text": final})
    return rows[-ACTIVITY_LIMIT:]


def final_message(run: Path) -> str:
    try:
        data, partial = read_private(run / "final.txt", RECORD_LIMIT, tail=True)
    except (OSError, ValueError):
        return ""
    text = display_text(data.decode("utf-8", errors="replace"))
    return ("… [earlier final text omitted]\n" if partial else "") + text


def optional_record(path: Path) -> dict:
    try:
        return record(path)
    except (OSError, ValueError, TypeError, RecursionError):
        return {}


def detail(root: Path, task: str, invocation: str, *, activity: bool = False) -> dict:
    if not TASK.fullmatch(task) or not RUN.fullmatch(invocation):
        raise ValueError("invalid selection")
    run = root / task / invocation
    if not all(private_dir(path) for path in (root, run.parent, run)):
        raise ValueError("unsafe selection")
    meta = metadata(run, task)
    events, partial = read_events(run)
    outcome = optional_record(run / "outcome.json")
    code = outcome.get("exit_code")
    exit_code = code if type(code) is int and -255 <= code <= 255 else None
    process = optional_record(run / "process.json")
    pid, start = process.get("pid"), process.get("starttime")
    live = (
        not outcome
        and type(pid) is int
        and 0 < pid <= 2**31 - 1
        and isinstance(start, str)
        and start.isdecimal()
        and process_identity(pid) == start
    )
    ended = timestamp(outcome.get("ended_at"))
    started = timestamp(meta["started_at"])
    end = ended or (datetime.now(UTC) if live else None)
    duration = max(0, int((end - started).total_seconds())) if end and started else None
    completed = any(e["type"] in ("turn.completed", "turn.failed") for e in events)
    if live:
        state = "Process active (not reconciled)"
    elif exit_code is not None and completed and not partial:
        state = "Stopped - reconcile"
    else:
        state = "Unknown - reconcile"
    usage = asdict(
        summarize_usage(
            (
                invocation_evidence(
                    run.name, {"metadata": meta, "events": events, "malformed": partial}
                ),
            )
        ).total
    )
    result = {
        **meta,
        "state": state,
        "exit_code": exit_code,
        "duration_seconds": duration,
        "partial": partial,
        "event_count": len(events),
        "tool_starts": sum(
            event["type"] == "item.started"
            and isinstance(event.get("item"), dict)
            and event["item"].get("type") in ("command_execution", "mcp_tool_call")
            for event in events
        ),
        "usage": usage,
        "events": [summarize_event(event) for event in events[-150:]],
    }
    if activity:
        result["activity"] = activity_rows(
            events, final_message(run) if exit_code is not None else ""
        )
    return result


SCRIPT = r"""
const select = document.querySelector('#run');
const output = document.querySelector('#summary');
const log = document.querySelector('#log');
const view = document.querySelector('#view');
let displayedKey = '';
let displayedContent = '';
function renderLog(data, key, mode) {
  const rows = mode === 'activity' ? data.activity :
    data.events.map(text => ({kind: 'event', text}));
  const serialized = JSON.stringify([data.partial, rows]);
  if (key === displayedKey && serialized === displayedContent) return;
  const changed = key !== displayedKey;
  const bottom = changed || log.scrollHeight - log.scrollTop - log.clientHeight < 20;
  const previousTop = log.scrollTop;
  log.replaceChildren();
  if (data.partial) {
    const notice = document.createElement('div');
    notice.className = 'notice';
    notice.textContent = 'Partial log: earlier or incomplete events omitted.';
    log.append(notice);
  }
  for (const row of rows) {
    const entry = document.createElement('div');
    entry.className = 'entry ' + row.kind;
    const label = document.createElement('div');
    label.className = 'label';
    label.textContent = row.kind.toUpperCase() + (row.status ? ' · ' + row.status : '');
    const body = document.createElement('div');
    body.textContent = row.kind === 'command' ? '$ ' + row.text : row.text;
    entry.append(label, body);
    if (row.output) {
      const result = document.createElement('div');
      result.className = 'command-output';
      result.textContent = row.output;
      entry.append(result);
    }
    log.append(entry);
  }
  displayedKey = key;
  displayedContent = serialized;
  log.scrollTop = bottom ? log.scrollHeight : previousTop;
}
async function get(path) {
  const response = await fetch(path, {cache: 'no-store'});
  if (!response.ok) throw Error('unavailable');
  return response.json();
}
async function refresh() {
  try {
    const rows = await get('/api/history');
    const previous = select.value;
    select.replaceChildren();
    for (const row of rows) {
      const option = document.createElement('option');
      option.value = row.task + '/' + row.run;
      option.textContent = row.task + ' · ' + row.run;
      select.append(option);
    }
    if (rows.some(row => row.task + '/' + row.run === previous))
      select.value = previous;
    if (!select.value) {
      output.textContent = 'No invocation evidence';
      log.textContent = '';
      displayedKey = '';
      return;
    }
    const selected = select.value;
    const mode = view.value;
    const [task, run] = selected.split('/');
    const query = new URLSearchParams({task, run});
    if (mode === 'activity') query.set('view', 'activity');
    const data = await get('/api/run?' + query);
    if (select.value !== selected || view.value !== mode) return;
    const n = value => value == null ? 'unknown' : value.toLocaleString();
    output.textContent = [
      data.state, data.model + ' / ' + data.effort,
      'Duration: ' + n(data.duration_seconds) + ' s',
      'Exit: ' + n(data.exit_code),
      'Tool starts: ' + n(data.tool_starts) + (data.partial ? ' (partial)' : ''),
      'Input: ' + n(data.usage.input_tokens),
      'Cached: ' + n(data.usage.cached_input_tokens),
      'Uncached: ' + n(data.usage.uncached_input_tokens),
      'Output: ' + n(data.usage.output_tokens),
      'Reasoning: ' + n(data.usage.reasoning_output_tokens),
      'Cache hit: ' + (data.usage.cache_hit_percent == null ?
        'unknown' : data.usage.cache_hit_percent.toFixed(2) + '%')
    ].join('  |  ');
    renderLog(data, selected + '/' + mode, mode);
  } catch {
    output.textContent = 'Monitor data unavailable';
    log.textContent = '';
    displayedKey = '';
  }
}
async function poll() {
  await refresh();
  setTimeout(poll, 2000);
}
poll();
"""
HTML = (
    """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Commander Monitor</title>
<style>
body{font:15px system-ui;background:#101820;color:#e2e8f0;max-width:1000px;
margin:32px auto;padding:0 18px}select{width:100%;padding:10px;font:inherit}
#summary{line-height:1.8;padding:16px 0}#log{white-space:pre-wrap;overflow-wrap:anywhere;
overflow:auto;height:60vh;background:#080d13;padding:18px;border-radius:8px;
font:13px/1.55 ui-monospace,Consolas,monospace}
#view{width:auto;margin:8px 0}.entry{padding:8px 0;border-bottom:1px solid #1e293b}
.label{font-size:11px;font-weight:bold;color:#94a3b8}.agent .label{color:#93c5fd}
.command .label{color:#7dd3fc}.command-output{color:#cbd5e1;margin-top:6px}
.file .label{color:#fcd34d}.final .label{color:#86efac}
.notice{color:#fcd34d;padding-bottom:8px}small{color:#94a3b8}
</style><h1>Commander Monitor</h1>
<label for="run">Execution history</label><select id="run"></select>
<p id="summary">Loading…</p>
<label for="view">Log view</label>
<select id="view"><option value="activity">Activity</option><option value="events">Events</option></select>
<small>Latest 150 activity entries / events from the bounded log tail. Polls every 2 seconds.
Internal only: log text may contain sensitive data despite basic masking.
Token usage is not quota. Task success requires independent review.</small>
<div id="log"></div><script>"""
    + SCRIPT
    + "</script></html>"
).encode()
CSP_HASH = base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode()


def handler(root: Path):
    class MonitorHandler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(3)
            super().setup()

        def log_message(self, *_args):
            pass

        def reply(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                f"default-src 'none'; script-src 'sha256-{CSP_HASH}'; "
                "style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'",
            )
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            host = f"127.0.0.1:{self.server.server_port}"
            if self.headers.get("Host") != host or self.headers.get("Origin") not in (
                None,
                "http://" + host,
            ):
                self.reply(403, b"Forbidden", "text/plain")
                return
            try:
                target = urlsplit(self.path)
                if target.scheme or target.netloc or target.fragment:
                    raise ValueError("invalid target")
                if target.path == "/" and not target.query:
                    self.reply(200, HTML, "text/html; charset=utf-8")
                    return
                if target.path == "/api/history" and not target.query:
                    data = history(root)
                elif target.path == "/api/run":
                    query = parse_qs(target.query, strict_parsing=True)
                    if (
                        set(query) not in ({"task", "run"}, {"task", "run", "view"})
                        or any(len(values) != 1 for values in query.values())
                        or query.get("view", ["activity"]) != ["activity"]
                    ):
                        raise ValueError("invalid query")
                    data = detail(
                        root,
                        query["task"][0],
                        query["run"][0],
                        activity="view" in query,
                    )
                else:
                    self.reply(404, b"Not found", "text/plain")
                    return
                body = json.dumps(data, allow_nan=False).encode()
            except (OSError, ValueError, TypeError, OverflowError, RecursionError):
                self.reply(400, b"Evidence unavailable", "text/plain")
                return
            self.reply(200, body, "application/json")

    return MonitorHandler


def bind_address(container_bind: bool) -> str:
    return "0.0.0.0" if container_bind else "127.0.0.1"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--container-bind",
        action="store_true",
        help="Compose only: bind inside container; publish host loopback port only",
    )
    args = parser.parse_args()
    root = Path.home() / ".local" / "state" / "commander-dispatch"
    with HTTPServer(
        (bind_address(args.container_bind), args.port), handler(root)
    ) as server:
        print(f"Commander Monitor: http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
