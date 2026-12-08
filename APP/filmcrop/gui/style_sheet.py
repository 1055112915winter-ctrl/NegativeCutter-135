"""Compatibility shim: the stylesheet lives in the shared UI package."""

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared_ui.style_sheet import build_stylesheet  # noqa: F401,E402
