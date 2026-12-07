"""Layer: Interfaces.
Responsibility: Preserve the installed dispatch CLI parsing, response and refusal contract.
Dependencies: application contracts, composition factories, CLI mapping, standard library.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from commander.application.dispatch.evidence import ReadRefusal as Refusal
from commander.composition.ci_handoff_deps import launcher, prepare_manifest
from commander.composition.dispatch_deps import (
    execution_dependencies,
    preflight_dependencies,
    receipt_context_for,
    status_dependencies,
)
from commander.interfaces.cli.assignment import assignment_request
from commander.interfaces.cli.dispatch import execution_response, status_response


def main() -> int:
    os.umask(0o077)
    parser = argparse.ArgumentParser(
        description="Operator-driven Codex dispatch; authorization must be verified independently."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("start", "resume", "status"):
        p = sub.add_parser(name)
        p.add_argument("--task", required=True)
        if name != "status":
            for flag in (
                "repository",
                "base",
                "branch",
                "worktree",
                "model",
                "effort",
                "prompt",
                "authorization",
            ):
                p.add_argument("--" + flag, required=True)
            p.add_argument("--automation-authorization")
            p.add_argument("--prepare-automation-authorization")
            p.add_argument("--automation-inputs")
            p.add_argument("--network", required=True, choices=("true", "false"))
        if name == "resume":
            p.add_argument("--session", required=True)
    context = sub.add_parser("receipt-context")
    context.add_argument("--task", required=True)
    context.add_argument("--invocation", required=True)
    args = parser.parse_args()
    try:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}", args.task):
            raise Refusal("Invalid task ID")
        if args.command == "receipt-context":
            print(json.dumps(receipt_context_for(args.task, args.invocation)))
            return 0
        # Status uses the same fixed registry; validation of its safety occurred on creation.
        if args.command == "status":
            use_case, legacy_records = status_dependencies()
            print(json.dumps(status_response(args.task, use_case, legacy_records)))
            return 0
        if args.prepare_automation_authorization or args.automation_inputs:
            if (
                not (args.prepare_automation_authorization and args.automation_inputs)
                or args.automation_authorization
            ):
                raise Refusal("Preparation requires inputs and output only")
            assignment = preflight_dependencies().execute(assignment_request(args))
            prepare_manifest(
                assignment,
                args.automation_inputs,
                args.prepare_automation_authorization,
            )
            print(json.dumps({"prepared": args.prepare_automation_authorization}))
            return 0
        start, resume = execution_dependencies(launcher(args.automation_authorization))
        use_case = start if args.command == "start" else resume
        result = use_case.execute(assignment_request(args))
        print(json.dumps(execution_response(result)))
        return 0 if result.exit_code == 0 else 1
    except (Refusal, OSError, ValueError) as exc:
        print(
            f"dispatch refused: {exc if isinstance(exc, Refusal) else 'local operation failed'}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
