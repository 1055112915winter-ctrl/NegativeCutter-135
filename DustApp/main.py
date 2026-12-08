"""PyInstaller entry point for the standalone dust app."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for extra in (str(ROOT / "APP"), str(ROOT / "src"), str(ROOT / "DustApp")):
    if extra not in sys.path:
        sys.path.insert(0, extra)

from dust_app.window import main

if __name__ == "__main__":
    raise SystemExit(main())
