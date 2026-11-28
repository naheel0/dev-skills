#!/usr/bin/env python
"""Backward-compatible launcher for the packaged dev-learn skill."""

import runpy
from pathlib import Path


root = Path(__file__).parent
script = root / "skills" / "dev-learn" / "dev-learn.py"
if not script.is_file():
    script = root / "dev-learn" / "dev-learn.py"
runpy.run_path(str(script), run_name="__main__")
