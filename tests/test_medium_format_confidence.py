"""P0-2 contract tests: 120 confidence must consume the real gap-quality signal.

Target behavior (not yet implemented):
  analyze_image_120 computes a genuine gap-quality score from the 120
  brightness projection (best of peak/valley polarity via _gap_quality_score),
  feeds it into _frame_confidence instead of the hard-coded 0.0, and exposes
  it as debug["gapQualityScore"].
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
FRAME_W = 400
GAP_W = 40
HEIGHT = 500
FILM_TOP = 50
FILM_BOTTOM = 450


def make_120_strip(gap_level, content_mean=100, noise=30, seed=1):
    """Horizontal 120 strip: 4 square (6x6) frames with bright flat gaps."""
    width = FRAMES * FRAME_W + (FRAMES - 1) * GAP_W
    rng = np.random.default_rng(seed)
    img = np.full((HEIGHT, width), 30, dtype=np.uint8)
    x = 0
    for k in range(FRAMES):
        block = content_mean + rng.integers(
            -noise, noise + 1, (FILM_BOTTOM - FILM_TOP, FRAME_W)
        )
        img[FILM_TOP:FILM_BOTTOM, x:x + FRAME_W] = block
        x += FRAME_W
        if k < FRAMES - 1:
            img[FILM_TOP:FILM_BOTTOM, x:x + GAP_W] = gap_level
            x += GAP_W
    return img


def analyze(img):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "strip.tif"
        Image.fromarray(img).save(path)
        return analyze_image_120(str(path), original_path=str(path), film_format="6x6")


class MediumFormatConfidenceTests(unittest.TestCase):
    def test_debug_exposes_gap_quality(self):
        result = analyze(make_120_strip(gap_level=230))
        self.assertEqual(result.get("frameCount"), FRAMES)
        debug = result.get("debug", {})
        self.assertIn("gapQualityScore", debug)
        self.assertGreater(debug["gapQualityScore"], 0)

    def test_confidence_uses_gap_signal(self):
        clean = analyze(make_120_strip(gap_level=230, noise=30))
        self.assertEqual(clean.get("frameCount"), FRAMES)
        clean_conf = [fr["confidence"] for fr in clean["frames"]]
        for conf in clean_conf:
            self.assertGreaterEqual(conf, 0.55)
        self.assertFalse(clean["needsReview"])

        # Same geometry, gap/content contrast compressed to ~3 %.
        degraded = analyze(make_120_strip(gap_level=104, content_mean=100, noise=1))
        self.assertEqual(degraded.get("frameCount"), FRAMES)
        degraded_conf = [fr["confidence"] for fr in degraded["frames"]]

        # With a real gap signal wired in, the washed-out strip must score
        # strictly lower; the legacy hard-coded 0.0 makes them identical.
        self.assertLess(
            float(np.mean(degraded_conf)),
            float(np.mean(clean_conf)),
            f"degraded mean confidence {np.mean(degraded_conf):.3f} is not "
            f"below clean mean {np.mean(clean_conf):.3f}",
        )


if __name__ == "__main__":
    unittest.main()
