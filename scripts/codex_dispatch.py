"""Compatibility entrypoint for source and /opt/commander-monitor installations."""

import sys
from pathlib import Path

# Direct script execution places scripts/, rather than its parent, on sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from commander.interfaces.dispatch import main

if __name__ == "__main__":
    sys.exit(main())
