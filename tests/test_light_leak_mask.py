"""P1-6 contract tests: light-leak / dust masking in the 135 pipeline.

Target behavior (not yet implemented):
  Before boundary detection the 135 pipeline builds a defect mask for
  localised anomalies — e.g. a light-leak band brighter than the gap plateau
  or dark dust — and excludes those columns/rows from the projection, so a
  leak sitting next to a gap can no longer masquerade as gap plateau and
  stretch the gap edge into frame content.

Red-state note: legacy code treats the leak (level 245 > plateau ~230) as
in-plateau, so gap3's right edge walks out to 2004 (truth 1980, +24 px) and
frame 4's left crop follows to 2002 (clean baseline 1989, +13 px); both fail
their <=12 px assertions.  The strip itself is legal: with the leak pixels
replaced by frame content the current detector lands every edge within ~4 px
(verified while authoring this test).
"""

import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from negativecutter_core.detector import analyze_image


FRAMES = 6
FRAME_W = 600
GAP_W = 60
HEIGHT = 600
FILM_TOP = 100
FILM_BOTTOM = 500
LEAK_LEVEL = 245          # brighter than the 230 gap plateau
LEAK_WIDTH = 25
LEAK_CENTER_OFFSET = 8    # leak centre sits 8 px past gap3's true right edge

# Deterministic clean-run baselines (seed=1, current detector, no leak):
CLEAN_GAP3_RE = 1980      # physical truth: 3*660 = gap3 spans 1920..1980
CLEAN_FRAME4_LEFT = 1989  # strict-3:2 rebuilt left edge of frame 4


def make_strip_with_leak():
    """135 six-frame strip; a vertical light-leak band straddles gap3's true
    right edge (gap3 spans 1920..1980; leak covers 1976..2000)."""
    width = FRAMES * FRAME_W + (FRAMES - 1) * GAP_W
    rng = np.random.default_rng(1)
    img = np.full((HEIGHT, width), 30, dtype=np.uint8)
    x = 0
    for k in range(FRAMES):
        img[FILM_TOP:FILM_BOTTOM, x:x + FRAME_W] = (
            100 + rng.integers(-30, 31, (FILM_BOTTOM - FILM_TOP, FRAME_W))
        )
        x += FRAME_W
        if k < FRAMES - 1:
            img[FILM_TOP:FILM_BOTTOM, x:x + GAP_W] = (
                230 + rng.integers(-3, 4, (FILM_BOTTOM - FILM_TOP, GAP_W))
            )
            x += GAP_W
    leak_x = CLEAN_GAP3_RE + LEAK_CENTER_OFFSET
    img[FILM_TOP:FILM_BOTTOM, leak_x - LEAK_WIDTH // 2:leak_x + (LEAK_WIDTH - LEAK_WIDTH // 2)] = LEAK_LEVEL
    return img


class LightLeakMaskTests(unittest.TestCase):
    def test_bright_leak_band_ignored(self):
        img = make_strip_with_leak()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "strip.tif"
            Image.fromarray(img).save(path)
            result = analyze_image(
                str(path),
                expected_frames=FRAMES,
                original_path=str(path),
                aspect_ratio=3 / 2,
                film_format="35mm",
            )
        self.assertEqual(result.get("frameCount"), FRAMES, result.get("error"))

        gap_edges = result.get("debug", {}).get("gapEdges")
        self.assertIsNotNone(gap_edges)
        gap3_le, gap3_re = gap_edges[2]
        self.assertLessEqual(
            abs(gap3_re - CLEAN_GAP3_RE), 12,
            f"gap3 right edge {gap3_re} swallowed the leak band "
            f"(truth {CLEAN_GAP3_RE})",
        )

        frame4 = result["frames"][3]
        self.assertLessEqual(
            abs(frame4["left"] - CLEAN_FRAME4_LEFT), 12,
            f"frame 4 left edge {frame4['left']} pushed into frame content by "
            f"the leak (clean baseline {CLEAN_FRAME4_LEFT})",
        )
        # gap3's left edge must not be dragged either
        self.assertLessEqual(
            abs(gap3_le - 1920), 12,
            f"gap3 left edge {gap3_le} moved off truth 1920",
        )


if __name__ == "__main__":
    unittest.main()
