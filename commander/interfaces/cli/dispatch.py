"""Layer: Interfaces.
Responsibility: Map typed status and usage results to the existing CLI contract.
Dependencies: application dispatch contracts and standard library.
"""

from dataclasses import asdict

from commander.application.dispatch.status import StatusRequest, StatusUseCase
from commander.application.dispatch.telemetry import UsageSummary


def usage_response(usage: UsageSummary) -> dict:
    result = asdict(usage)
    result["turns"] = list(result["turns"])
    result["incomplete_invocations"] = list(result["incomplete_invocations"])
    return result


def status_response(task: str, use_case: StatusUseCase) -> dict:
    result = use_case.execute(StatusRequest(task))
    return {
        "task": result.task,
        "state": result.invocation.state.value,
        "session": result.invocation.session,
        "change_evidence": result.invocation.change_evidence,
        "exit_code": result.exit_code,
        "log_directory": result.log_directory,
        "usage": usage_response(result.usage),
        "note": "Task completion, publication and CI require independent evidence.",
    }
