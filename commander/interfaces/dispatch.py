"""Operator-driven Codex dispatch; authorization must be verified independently."""

from __future__ import annotations

import argparse
import json
import os
import sys

from commander.application.dispatch_contracts import DispatchRequest, Refusal
from commander.composition.dispatch import build_dispatch


def main() -> int:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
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
            p.add_argument("--network", required=True, choices=("true", "false"))
        if name == "resume":
            p.add_argument("--session", required=True)
    args = parser.parse_args()
    try:
        result = build_dispatch().execute(DispatchRequest(**vars(args)))
        print(json.dumps(result.payload))
        return result.exit_code
    except (Refusal, OSError, ValueError) as exc:
        print(
            f"dispatch refused: {exc if isinstance(exc, Refusal) else 'local operation failed'}",
            file=sys.stderr,
        )
        return 1
