"""NegativeCutter macOS B design system."""

from PyQt6.QtGui import QColor

# Surfaces
PAGE_BG = "#191a1c"
CARD_BG = "#242528"
SURFACE_BG = "#303135"
PANEL_BG = "#404246"
CANVAS_BG = "#050708"
CANVAS_BG_LIGHT = "#eceff2"

# Text
TEXT_PRIMARY = "#f4f5f8"
TEXT_SECONDARY = "#bfc3ca"
TEXT_TERTIARY = "#bfc3ca"

# Accents
BRAND = "#076adf"
BRAND_LIGHT = "#1677ee"
BRAND_DIM = "#0055bb"
ERROR = "#ffafa1"
FOCUS = "#339aff"

# Borders
BORDER_LIGHT = "#303135"
BORDER_WARM = "#404246"
BORDER_HOVER = "#515359"
RING_WARM = "#c9ced0"

# Buttons
BTN_SAND_BG = PANEL_BG
BTN_SAND_TEXT = TEXT_PRIMARY
BTN_BRAND_BG = BRAND
BTN_BRAND_TEXT = "#ffffff"
BTN_DARK_BG = BORDER_HOVER
BTN_DARK_TEXT = TEXT_PRIMARY

# Frame overlays: related metallic tones remain distinguishable on scans.
_FRAME_QCOLORS = [
    QColor(215, 167, 94),
    QColor(232, 193, 126),
    QColor(185, 137, 72),
    QColor(237, 240, 238),
    QColor(166, 174, 178),
    QColor(202, 122, 74),
]


def frame_color(idx: int) -> QColor:
    return _FRAME_QCOLORS[idx % len(_FRAME_QCOLORS)]
