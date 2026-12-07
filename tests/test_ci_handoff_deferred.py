"""Deferred composition does not activate an unauthorized invocation."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from commander.application.dispatch.execution import ExecutionResult
from commander.composition.ci_handoff_deps import DeferredAuthorizedHandoff


@pytest.mark.parametrize(
    "state,rc,task",
    [
        ("RUNNING", 0, "task"),
        ("STOPPED_RECONCILE", 1, "task"),
        ("STOPPED_RECONCILE", 0, "other"),
    ],
)
def test_ineligible_execution_never_requests_inputs(state, rc, task):
    factory = Mock()
    assignment = SimpleNamespace(binding=SimpleNamespace(task="task"))
    result = ExecutionResult(task, state, "", "/tmp/run", rc)
    assert DeferredAuthorizedHandoff(factory).execute(assignment, result) is None
    factory.assert_not_called()


def test_no_authorized_inputs_means_no_handoff():
    factory = Mock(return_value=None)
    assignment = SimpleNamespace(binding=SimpleNamespace(task="task"))
    result = ExecutionResult("task", "STOPPED_RECONCILE", "", "/tmp/run", 0)
    assert DeferredAuthorizedHandoff(factory).execute(assignment, result) is None
    factory.assert_called_once_with(assignment, result)
