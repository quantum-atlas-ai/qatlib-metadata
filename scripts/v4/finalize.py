#!/usr/bin/env python3
"""Thin CLI for the Metadata v4 final integrity gate."""

import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))

from qatlib_metadata.finalize import main


if __name__ == "__main__":
    raise SystemExit(main())
