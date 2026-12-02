"""P0-6 contract tests: max-channel projection candidate for the 135 pipeline.

Target behavior (not yet implemented):
  For colour input the detector builds two projection candidates — the mean
  grayscale and max(R, G, B) — scores both by gap shape / variance, switches
  to the max-channel projection only when it wins by >= 10 %, and reports the
  choice as debug["channelMode"] in {"mean", "max"}.  Grayscale input always
  reports "mean".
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


def make_color_strip(gap_rgb, content_rgb, noise=20, seed=1):
    """Horizontal 135 strip with colour-channel-controlled gaps/content."""
    width = FRAMES * FRAME_W + (FRAMES - 1) * GAP_W
    rng = np.random.default_rng(seed)
    img = np.full((HEIGHT, width, 3), 30, dtype=np.uint8)
    x = 0
    for k in range(FRAMES):
        block = np.clip(
            np.array(content_rgb)[None, None, :]
            + rng.integers(-noise, noise + 1,
                           (FILM_BOTTOM - FILM_TOP, FRAME_W, 3)),
            0, 255,
        ).astype(np.uint8)
        img[FILM_TOP:FILM_BOTTOM, x:x + FRAME_W] = block
        x += FRAME_W
        if k < FRAMES - 1:
            # Slight texture so gap plateaus carry strict local maxima.
            gap = np.clip(
                np.array(gap_rgb)[None, None, :]
                + rng.integers(-3, 4, (FILM_BOTTOM - FILM_TOP, GAP_W, 3)),
                0, 255,
            ).astype(np.uint8)
            img[FILM_TOP:FILM_BOTTOM, x:x + GAP_W] = gap
            x += GAP_W
    return img


def make_gray_strip(seed=1):
    rng = np.random.default_rng(seed)
    width = FRAMES * FRAME_W + (FRAMES - 1) * GAP_W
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
    return img


def analyze_135(img):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "strip.tif"
        Image.fromarray(img).save(path)
        return analyze_image(
            str(path),
            expected_frames=FRAMES,
            original_path=str(path),
            aspect_ratio=3 / 2,
            film_format="35mm",
        )


class MaxChannelProjectionTests(unittest.TestCase):
    def test_debug_reports_channel_mode(self):
        img = make_color_strip(gap_rgb=(230, 230, 230), content_rgb=(100, 100, 100))
        result = analyze_135(img)
        self.assertIn("channelMode", result.get("debug", {}))

    def test_max_channel_rescues_washed_gaps(self):
        # Gap is bright only in R: RGB(220,40,40).  Content is G/B-dominant
        # (30,120,100).  Mean-grayscale (ITU-R 601) gap ~= 94 vs content ~ 91
        # (< 5 % contrast), while max(R,G,B) keeps 220 vs 120 (~83 %).
        img = make_color_strip(gap_rgb=(220, 40, 40), content_rgb=(30, 120, 100))
        result = analyze_135(img)
        debug = result.get("debug", {})
        self.assertEqual(debug.get("channelMode"), "max")
        self.assertEqual(result.get("frameCount"), FRAMES)
        self.assertFalse(result.get("needsReview", True))

    def test_grayscale_keeps_mean(self):
        # Red on legacy code too (the debug field does not exist yet).
        result = analyze_135(make_gray_strip())
        self.assertEqual(result.get("debug", {}).get("channelMode"), "mean")


if __name__ == "__main__":
    unittest.main()
