"""Compatibility shim: theme tokens live in the shared UI package."""

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared_ui.theme import *  # noqa: F401,F403,E402
