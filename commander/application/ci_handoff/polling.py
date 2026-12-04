"""Layer: Application.
Responsibility: Bounded read-only polling with monotonic time and no lock scope.
Dependencies: feature-local evidence/decision policy and Python standard library.
"""

import math
from collections.abc import Callable
from dataclasses import dataclass

from commander.application.ci_handoff.evidence import (
    Decision,
    EvidenceUnavailable,
    HandoffRequest,
    IEvidenceReader,
    InvalidInput,
    Outcome,
    TransientReadError,
)
from commander.application.ci_handoff.policy import decide, validate_request


@dataclass(frozen=True)
class PollSettings:
    interval: float = 30.0
    overall_timeout: float = 1800.0
    request_timeout: float = 15.0
    transient_limit: int = 3


DEFAULT_SETTINGS = PollSettings()


class PollHandoff:
    def __init__(
        self,
        reader: IEvidenceReader,
        monotonic: Callable[[], float],
        sleep: Callable[[float], None],
        settings: PollSettings = DEFAULT_SETTINGS,
    ):
        if type(settings) is not PollSettings or any(
            type(value) not in (float, int) or not math.isfinite(value) or value <= 0
            for value in (
                settings.interval,
                settings.overall_timeout,
                settings.request_timeout,
            )
        ):
            raise InvalidInput("Invalid polling bounds")
        if (
            settings.request_timeout > 15
            or settings.overall_timeout > 1800
            or type(settings.transient_limit) is not int
            or not 1 <= settings.transient_limit <= 3
        ):
            raise InvalidInput("Polling exceeds approved bounds")
        self.reader, self.monotonic, self.sleep, self.settings = (
            reader,
            monotonic,
            sleep,
            settings,
        )

    def execute(self, request: HandoffRequest) -> Decision:
        validate_request(request)
        settings = self.settings
        last_time = self.monotonic()
        if type(last_time) not in (int, float) or not math.isfinite(last_time):
            raise InvalidInput("Invalid monotonic clock")
        deadline = last_time + settings.overall_timeout
        pending = Decision(Outcome.PENDING, "Awaiting evidence")
        errors = 0

        def now() -> float:
            nonlocal last_time
            value = self.monotonic()
            if (
                type(value) not in (int, float)
                or not math.isfinite(value)
                or value < last_time
            ):
                raise EvidenceUnavailable("Monotonic clock is invalid")
            last_time = value
            return value

        def timeout() -> Decision:
            return Decision(
                Outcome.TIMEOUT,
                "Deadline reached; evidence remains pending",
                pending.run_id,
                pending.attempt,
                pending.tested_merge,
            )

        try:
            while True:
                remaining = deadline - now()
                if remaining <= 0:
                    return timeout()
                try:
                    snapshot = self.reader.read(
                        request, timeout=min(settings.request_timeout, remaining)
                    )
                    errors = 0
                except TransientReadError:
                    errors += 1
                    if errors >= settings.transient_limit:
                        return Decision(
                            Outcome.UNAVAILABLE, "Transient read limit reached"
                        )
                else:
                    # A late reply cannot turn an expired observation into PASS.
                    if now() >= deadline:
                        return timeout()
                    pending = decide(request, snapshot)
                    if pending.outcome is not Outcome.PENDING:
                        return pending
                remaining = deadline - now()
                if remaining <= 0:
                    return timeout()
                before_sleep = now()
                if before_sleep >= deadline:
                    return timeout()
                self.sleep(min(settings.interval, deadline - before_sleep))
                if now() <= before_sleep:
                    return Decision(
                        Outcome.UNAVAILABLE, "Polling clock made no progress"
                    )
        except EvidenceUnavailable:
            return Decision(Outcome.UNAVAILABLE, "Evidence read or clock unavailable")
        except (KeyboardInterrupt, InterruptedError):
            return Decision(
                Outcome.INTERRUPTED, "Polling interrupted; reconcile pending"
            )
