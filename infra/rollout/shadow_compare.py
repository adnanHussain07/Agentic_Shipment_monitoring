"""Replays the golden cases on this version and compares them with the promoted one."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from evals.shadow import main

if __name__ == "__main__":
    raise SystemExit(main())
