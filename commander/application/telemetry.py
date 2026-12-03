"""Pure interpretation of dispatch usage and worktree evidence."""

import json
from pathlib import Path


def change_evidence(before: object, after: object) -> str:
    if not isinstance(before, dict) or not isinstance(after, dict):
        return "unknown"
    if (
        not before.get("head")
        or not after.get("head")
        or type(before.get("dirty")) is not bool
        or type(after.get("dirty")) is not bool
    ):
        return "unknown"
    if before["head"] != after["head"] or before["dirty"] != after["dirty"]:
        return "changed"
    return "unknown" if before["dirty"] else "unchanged"


def telemetry(runs: list[tuple[Path, dict]]) -> dict:
    keys = (
        "input_tokens",
        "cached_input_tokens",
        "cache_write_input_tokens",
        "output_tokens",
        "reasoning_output_tokens",
    )
    turns, seen = [], set()
    incomplete_invocations = []
    ambiguous_duplicates = False
    for run, result in runs:
        if result["malformed"] or not any(
            e["type"] in ("turn.completed", "turn.failed") for e in result["events"]
        ):
            incomplete_invocations.append(run.name)
        for event in result["events"]:
            if event["type"] not in ("turn.completed", "turn.failed"):
                continue
            fingerprint = json.dumps(event, sort_keys=True, separators=(",", ":"))
            if fingerprint in seen:
                ambiguous_duplicates = True
                continue
            seen.add(fingerprint)
            usage = event.get("usage")
            valid = isinstance(usage, dict)
            values = {}
            for key in keys:
                value = usage.get(key) if valid else None
                values[key] = value if type(value) is int and value >= 0 else None
            if (
                values["input_tokens"] is not None
                and values["cached_input_tokens"] is not None
                and values["cached_input_tokens"] > values["input_tokens"]
            ):
                values["cached_input_tokens"] = None
            if (
                values["output_tokens"] is not None
                and values["reasoning_output_tokens"] is not None
                and values["reasoning_output_tokens"] > values["output_tokens"]
            ):
                values["reasoning_output_tokens"] = None
            if (
                values["input_tokens"] is not None
                and values["cached_input_tokens"] is not None
                and values["cached_input_tokens"] <= values["input_tokens"]
            ):
                values["uncached_input_tokens"] = (
                    values["input_tokens"] - values["cached_input_tokens"]
                )
            else:
                values["uncached_input_tokens"] = None
            inp, cached = values["input_tokens"], values["cached_input_tokens"]
            values["cache_hit_percent"] = (
                cached * 100 / inp
                if inp and cached is not None and cached <= inp
                else None
            )
            unknown = set(usage) - set(keys) if valid else set()
            turns.append(
                {
                    "invocation": run.name,
                    "model": result["metadata"]["model"],
                    "effort": result["metadata"]["effort"],
                    "outcome": event["type"],
                    "usage": values,
                    "unknown_fields_present": bool(unknown),
                }
            )
    totals = {}
    for key in (*keys, "uncached_input_tokens"):
        values = [t["usage"][key] for t in turns]
        totals[key] = (
            sum(v for v in values if v is not None)
            if values and all(v is not None for v in values)
            else None
        )
    if ambiguous_duplicates or incomplete_invocations:
        totals = {key: None for key in totals}
    inp, cached = totals["input_tokens"], totals["cached_input_tokens"]
    totals["cache_hit_percent"] = (
        cached * 100 / inp if inp and cached is not None and cached <= inp else None
    )
    return {
        "turns": turns,
        "total": totals,
        "incomplete_invocations": incomplete_invocations,
        "ambiguous_duplicate_records": ambiguous_duplicates,
        "deduplication": "Identical records may be replays or distinct turns; aggregate is unknown when ambiguous",
    }
