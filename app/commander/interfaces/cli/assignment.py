"""Layer: Interfaces.
Responsibility: Map CLI arguments to typed assignment requests.
Dependencies: application preflight contracts and standard library.
"""

import argparse

from commander.application.dispatch.evidence import ReadRefusal
from commander.application.dispatch.preflight import (
    ResumeAssignment,
    StartAssignment,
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
