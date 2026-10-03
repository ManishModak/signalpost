"""Signalpost standalone production runner shim.

Forwards to src/signalpost/run.py to eliminate duplicated code (FEEDBACK-2 D3).
"""

from __future__ import annotations

from pathlib import Path
import runpy
import sys

ROOT = Path(__file__).resolve().parent if (Path(__file__).resolve().parent / "src").exists() else Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

TARGET = SRC / "signalpost" / "run.py"

if __name__ == "__main__":
    runpy.run_path(str(TARGET), run_name="__main__")
