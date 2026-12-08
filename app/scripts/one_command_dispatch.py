"""Layer: Interfaces.
Responsibility: Accept trusted operator snapshot/settings and emit one startup JSON object.
Dependencies: dispatch application and composition, standard library.
"""

import argparse
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from commander.application.ci_handoff.evidence import EvidenceUnavailable
from commander.application.dispatch.evidence import ReadRefusal
from commander.application.dispatch.one_command import StartupSummary
from commander.composition.one_command_deps import (
    one_command_dependencies,
    operator_inputs,
)
from commander.composition.preparation_deps import preparation_dependencies
from commander.composition.preparation_manifest import manifest_values


def publish_manifest(prepared, destination):
    from commander.composition.ci_handoff_deps import write_manifest

    write_manifest(prepared.assignment, manifest_values(prepared), destination)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Trusted operator one-command dispatch (Linux)"
    )
    for flag in ("approved-snapshot", "settings", "checkout", "worktree", "artifacts"):
        parser.add_argument("--" + flag, required=True)
    args = parser.parse_args(argv)
    os.umask(0o077)
    task = "unknown"
    try:
        if sys.platform != "linux":
            raise ReadRefusal("Existing launcher requires Linux")
        with operator_inputs(args.approved_snapshot, args.settings) as inputs:
            snapshot, settings, github, notion, exchange = inputs
            task = snapshot.task
            operation = one_command_dependencies(
                snapshot,
                settings,
                checkout=Path(args.checkout),
                worktree=Path(args.worktree),
                artifacts=Path(args.artifacts),
                github=github,
                notion=notion,
                exchange=exchange,
                preparation_factory=preparation_dependencies,
                publish_manifest=publish_manifest,
            )
            summary = operation.execute(snapshot, settings)
    except (ReadRefusal, EvidenceUnavailable, OSError, ValueError, TypeError, KeyError):
        summary = StartupSummary(
            task, "refused", error="Operator input or startup unavailable"
        )
    print(json.dumps(asdict(summary), sort_keys=True))
    return 0 if summary.status in ("running", "starting") else 1


if __name__ == "__main__":
    sys.exit(main())
