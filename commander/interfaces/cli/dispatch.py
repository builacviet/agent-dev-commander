"""Layer: Interfaces.
Responsibility: Map typed status and usage results to the existing CLI contract.
Dependencies: application dispatch contracts and standard library.
"""

from dataclasses import asdict

from commander.application.dispatch.execution import ExecutionResult
from commander.application.dispatch.status import StatusRequest, StatusUseCase
from commander.application.dispatch.telemetry import UsageSummary


def usage_response(
    usage: UsageSummary, legacy_records: dict[str, dict] | None = None
) -> dict:
    result = asdict(usage)
    result["turns"] = list(result["turns"])
    result["incomplete_invocations"] = list(result["incomplete_invocations"])
    if legacy_records is not None:
        for turn in result["turns"]:
            meta = legacy_records[turn["invocation"]]["metadata"]
            # Retain original wire values and missing-key failures at this legacy
            # boundary, never in the application usage/state decisions.
            turn["model"] = meta["model"]
            turn["effort"] = meta["effort"]
    return result


def status_response(
    task: str, use_case: StatusUseCase, legacy_records: dict[str, dict] | None = None
) -> dict:
    result = use_case.execute(StatusRequest(task))
    exit_code = result.exit_code
    if legacy_records is not None:
        outcome = legacy_records[result.invocation_id]["outcome"]
        exit_code = outcome.get("exit_code") if outcome else None
    return {
        "task": result.task,
        "state": result.invocation.state.value,
        "session": result.invocation.session,
        "change_evidence": result.invocation.change_evidence,
        "exit_code": exit_code,
        "log_directory": result.log_directory,
        "usage": usage_response(result.usage, legacy_records),
        "note": "Task completion, publication and CI require independent evidence.",
    }


def execution_response(result: ExecutionResult) -> dict:
    return {
        **asdict(result),
        "note": "Exit is not proof of task completion; inspect status and reconcile independently.",
    }
