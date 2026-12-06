"""Layer: Interfaces.
Responsibility: Map legacy CLI arguments and verified authority serialization.
Dependencies: application preflight contracts and standard library.
"""

import argparse
from dataclasses import asdict
from pathlib import Path

from commander.application.dispatch.evidence import ReadRefusal
from commander.application.dispatch.preflight import (
    ResumeAssignment,
    StartAssignment,
    VerifiedAssignment,
)


def assignment_request(args: argparse.Namespace) -> StartAssignment | ResumeAssignment:
    values = {
        name: getattr(args, name) for name in StartAssignment.__dataclass_fields__
    }
    if args.command == "start":
        return StartAssignment(**values)
    if args.command == "resume":
        return ResumeAssignment(**values, session=args.session)
    raise ReadRefusal("Invalid assignment operation")


def assignment_response(result: VerifiedAssignment) -> tuple[Path, dict]:
    authority = asdict(result.binding)
    if result.session is not None:
        authority["session"] = result.session
        authority["prior_invocation"] = result.prior_invocation
    return Path(result.binding.worktree), authority
