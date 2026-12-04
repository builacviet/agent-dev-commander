"""Layer: Interfaces.
Responsibility: Preserve the source and installed Monitor launcher.
Dependencies: Monitor CLI interface and standard library.
"""

import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from commander.interfaces.monitor.http import main

if __name__ == "__main__":
    main()
