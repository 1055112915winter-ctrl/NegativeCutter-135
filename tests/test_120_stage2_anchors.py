"""P1-3 contract tests: 120 Stage 2 must reuse Stage 1 anchor positions.

Target behavior (not yet implemented):
  ``_detect_120_gaps`` Stage 1 already locates a real gradient anchor per gap
  inside a ±12 % pitch window while selecting the frame count.  Stage 2 must
  centre its fine edge search on those anchors instead of the equal-pitch
  positions, so a strip whose frame pitch drifts along the roll (scanner feed
  irregularity) is tracked exactly.

Red-state note: legacy Stage 2 re-centres every gap search on ``f * pitch``.
With alternating ±8..9 % pitch drift the second gap's centre sits 42 px off
the pitch grid; the legacy fine search locks onto a wrong peak pair and lands
44/91 px away from the truth, failing the <=25 px assertion.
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

from negativecutter_core.detector import analyze_image_120


FRAMES = 4
FRAME_W = 480   # square 6x6 frames: film cross span is 480 too
GAP_W = 40
HEIGHT = 600
FILM_TOP = 60
FILM_BOTTOM = 540
# Alternating pitch drift (+9 % / -8 % / +9 % of pitch, cumulative).  Every
# gap centre stays inside Stage 1's ±12 % search window, but the gaps are far
# from the equal-pitch grid Stage 2 assumes.
PITCH_DRIFT = (0.09, -0.08, 0.09)


def make_drifting_strip(seed=3):
    pitch = FRAME_W + GAP_W
    gap_centers = [
        int((f + 1) * pitch - GAP_W / 2 + PITCH_DRIFT[f] * pitch)
        for f in range(FRAMES - 1)
    ]
    width = FRAMES * FRAME_W + (FRAMES - 1) * GAP_W
    # widen canvas so drifted gaps keep the trailing frame fully inside
    width = int(gap_centers[-1] + GAP_W / 2 + FRAME_W)
    rng = np.random.default_rng(seed)
    img = np.full((HEIGHT, width), 30, dtype=np.uint8)
    img[FILM_TOP:FILM_BOTTOM, :] = (
        100 + rng.integers(-30, 31, (FILM_BOTTOM - FILM_TOP, width))
    )
    gaps = []
    for c in gap_centers:
        le, re = c - GAP_W // 2, c - GAP_W // 2 + GAP_W
        img[FILM_TOP:FILM_BOTTOM, le:re] = (
            225 + rng.integers(-3, 4, (FILM_BOTTOM - FILM_TOP, GAP_W))
        )
        gaps.append((le, re))
    return img, gaps


class Stage2AnchorTests(unittest.TestCase):
    def test_drifting_pitch_gaps_tracked(self):
        img, gaps = make_drifting_strip()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "strip.tif"
            Image.fromarray(img).save(path)
            result = analyze_image_120(str(path), original_path=str(path), film_format="6x6")
        self.assertEqual(result.get("frameCount"), FRAMES, result.get("error"))
        gap_edges = result.get("debug", {}).get("gapEdges")
        self.assertIsNotNone(gap_edges)
        self.assertEqual(len(gap_edges), FRAMES - 1)
        for (le, re), (tle, tre) in zip(gap_edges, gaps):
            with self.subTest(truth=(tle, tre)):
                self.assertLessEqual(
                    abs(le - tle), 25,
                    f"gap left edge {le} is {abs(le - tle)} px from truth {tle} "
                    f"(pitch drift exceeds the equal-pitch Stage 2 model)",
                )
                self.assertLessEqual(
                    abs(re - tre), 25,
                    f"gap right edge {re} is {abs(re - tre)} px from truth {tre} "
                    f"(pitch drift exceeds the equal-pitch Stage 2 model)",
                )


if __name__ == "__main__":
    unittest.main()
