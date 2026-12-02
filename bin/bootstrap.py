#!/usr/bin/env python3
"""Source-tree launcher; no installation or external dependencies needed."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from provisioner.ubuntu.bootstrap import main

if __name__ == "__main__":
    raise SystemExit(main())
