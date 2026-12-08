"""Compatibility shim: brand assets live in the shared UI package."""

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared_ui.logo import create_app_icon, create_header_logo_pixmap  # noqa: F401,E402
