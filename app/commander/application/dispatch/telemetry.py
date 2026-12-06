"""Layer: Application.
Responsibility: Interpret typed usage evidence and preserve uncertainty.
Dependencies: dispatch evidence and standard library.
"""

from dataclasses import dataclass, fields, replace

from commander.application.dispatch.evidence import InvocationEvidence, UsageValues


@dataclass(frozen=True)
class TurnUsage:
    invocation: str
    model: str | None
    effort: str | None
    outcome: str
    usage: UsageValues
    unknown_fields_present: bool


@dataclass(frozen=True)
class UsageSummary:
    turns: tuple[TurnUsage, ...]
    total: UsageValues
    incomplete_invocations: tuple[str, ...]
    ambiguous_duplicate_records: bool
    deduplication: str = "Identical records may be replays or distinct turns; aggregate is unknown when ambiguous"


def interpret_usage(usage: UsageValues) -> UsageValues:
    inp, cached = usage.input_tokens, usage.cached_input_tokens
    output, reasoning = usage.output_tokens, usage.reasoning_output_tokens
    if inp is not None and cached is not None and cached > inp:
        cached = None
    if output is not None and reasoning is not None and reasoning > output:
        reasoning = None
    return replace(
        usage,
        cached_input_tokens=cached,
        reasoning_output_tokens=reasoning,
        uncached_input_tokens=inp - cached
        if inp is not None and cached is not None
        else None,
        cache_hit_percent=cached * 100 / inp if inp and cached is not None else None,
    )


def summarize_usage(runs: tuple[InvocationEvidence, ...]) -> UsageSummary:
    turns, seen, incomplete = [], set(), []
    duplicates = False
    for run in runs:
        if run.malformed or not any(
            e.kind in ("turn.completed", "turn.failed") for e in run.events
        ):
            incomplete.append(run.invocation)
        for event in run.events:
            if event.kind not in ("turn.completed", "turn.failed"):
                continue
            if event.fingerprint in seen:
                duplicates = True
                continue
            seen.add(event.fingerprint)
            turns.append(
                TurnUsage(
                    run.invocation,
                    run.model,
                    run.effort,
                    event.kind,
                    interpret_usage(event.usage),
                    event.unknown_usage_fields,
                )
            )
    totals = []
    for field in fields(UsageValues):
        if field.name == "cache_hit_percent":
            continue
        values = [getattr(t.usage, field.name) for t in turns]
        totals.append(
            sum(values)
            if values
            and all(v is not None for v in values)
            and not duplicates
            and not incomplete
            else None
        )
    inp, cached = totals[:2]
    total = UsageValues(
        *totals,
        cached * 100 / inp if inp and cached is not None and cached <= inp else None,
    )
    return UsageSummary(tuple(turns), total, tuple(incomplete), duplicates)
