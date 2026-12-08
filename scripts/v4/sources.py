#!/usr/bin/env python3
"""Thin CLI for Metadata v4 source acquisition."""

import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))

from qatlib_metadata.sources import main


if __name__ == "__main__":
    raise SystemExit(main())
