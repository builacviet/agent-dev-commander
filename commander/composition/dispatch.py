"""Construct dispatch dependencies without executing use cases."""

from commander.application.dispatch import DispatchUseCase
from commander.application.state import StateQueries
from commander.infrastructure.dispatch_runtime import DispatchRuntime
from commander.infrastructure.dispatch_state import DispatchState, PrivateStateReader


def build_state_queries() -> StateQueries:
    return StateQueries(DispatchState(), PrivateStateReader(), DispatchRuntime())


def build_dispatch() -> DispatchUseCase:
    state = DispatchState()
    runtime = DispatchRuntime()
    return DispatchUseCase(
        state, runtime, StateQueries(state, PrivateStateReader(), runtime)
    )
