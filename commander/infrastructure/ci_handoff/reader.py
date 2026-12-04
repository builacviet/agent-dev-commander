"""Layer: Infrastructure.
Responsibility: Assemble fresh typed CI Snapshot from read-only evidence sources.
Dependencies: CI application contracts/policy validation and CI read adapters.
"""

from collections.abc import Callable
from dataclasses import replace
from typing import Protocol

from commander.application.ci_handoff.evidence import (
    EvidenceUnavailable,
    HandoffRequest,
    Invocation,
    LocalHandoff,
    Publication,
    Snapshot,
    State,
    TransientReadError,
)
from commander.application.ci_handoff.policy import validate_request
from commander.infrastructure.ci_handoff import ReadBudget
from commander.infrastructure.ci_handoff.github import GitHubEvidenceReader
from commander.infrastructure.ci_handoff.notion import NotionTaskReader
from commander.infrastructure.ci_handoff.registry import RegistryReader


class IVerifiedHandoffSource(Protocol):
    def read(
        self, request: HandoffRequest, *, timeout: float
    ) -> tuple[Invocation, LocalHandoff, Publication] | None:
        """Supply independently verified current evidence for the exact binding.

        Integration must authenticate current authorization/latest invocation,
        local checks/AC acceptance and confirmed publication independently of
        exit code, agent text and PR body. None means these sources are absent.
        There is no live implementation or new persistence format in this task.
        Any later I/O implementation must enforce the supplied remaining budget.
        """
        ...


class EvidenceReader:
    def __init__(
        self,
        github: GitHubEvidenceReader,
        notion: NotionTaskReader,
        registry: RegistryReader,
        verified: IVerifiedHandoffSource,
        monotonic: Callable[[], float],
    ):
        self.github, self.notion, self.registry = github, notion, registry
        self.verified, self.clock = verified, monotonic

    def read(self, request: HandoffRequest, *, timeout: float) -> Snapshot:
        validate_request(request)
        budget = ReadBudget(timeout, self.clock)
        try:
            return self._read(request, budget)
        except TransientReadError:
            raise TransientReadError("CI evidence temporarily unavailable") from None
        except EvidenceUnavailable:
            raise EvidenceUnavailable(
                "CI evidence incomplete or inconsistent"
            ) from None
        except (TimeoutError, ConnectionError, OSError):
            raise TransientReadError(
                "Evidence source temporarily unavailable"
            ) from None
        except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
            raise EvidenceUnavailable("Malformed evidence source") from None

    def _read(self, request: HandoffRequest, budget: ReadBudget) -> Snapshot:
        observed = self.registry.read(request, budget)
        current = self.notion.current(request.binding.task, budget)
        pr = self.github.pull_request(request, budget)
        runs = self.github.runs(request, budget)
        if self.registry.read(request, budget) != observed:
            raise EvidenceUnavailable("Registry changed during observation")
        if self.github.pull_request(request, budget) != pr:
            raise EvidenceUnavailable("PR changed during observation")
        current = self.notion.current(request.binding.task, budget) and current
        supplied = self.verified.read(request, timeout=budget.remaining())
        budget.remaining()
        if supplied is None:
            return Snapshot(
                Invocation(
                    observed.binding,
                    observed.binding,
                    False,
                    observed.terminal,
                    observed.exit_code,
                ),
                LocalHandoff(
                    observed.binding,
                    observed.head,
                    observed.clean,
                    False,
                    State.AMBIGUOUS,
                    State.AMBIGUOUS,
                ),
                Publication(observed.binding, request.pr, request.head, False),
                pr,
                True,
                runs,
            )
        if (
            type(supplied) is not tuple
            or len(supplied) != 3
            or tuple(type(item) for item in supplied)
            != (Invocation, LocalHandoff, Publication)
        ):
            raise EvidenceUnavailable("Malformed verified handoff source")
        invocation, local, publication = supplied
        invocation = replace(
            invocation,
            binding=observed.binding,
            authorization_current=(
                invocation.authorization_current is True
                and current
                and observed.latest
                and invocation.binding == observed.binding
                and invocation.terminal is observed.terminal
                and invocation.exit_code == observed.exit_code
                and type(invocation.exit_code) is type(observed.exit_code)
            ),
            terminal=observed.terminal,
            exit_code=observed.exit_code,
        )
        local = replace(
            local,
            clean=(
                local.clean is True and observed.clean and local.head == observed.head
            ),
        )
        return Snapshot(invocation, local, publication, pr, True, runs)
