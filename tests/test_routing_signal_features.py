"""P1-5 contract tests: signal-feature routing between the 135 and 120 pipelines.

Target behavior (not yet implemented):
  When no ``film_format`` is given and ``expected_frames == 0``, routing must
  look at signal features (gap structure / sprocket-free regular gaps / frame
  geometry consistency) instead of the raw image aspect ratio alone:

  * a long 120 roll (ratio ~8.6, outside the (2, 5) auto-geometry window) with
    regular sprocket-free gaps must route to the 120 pipeline
    (``debug["mode"] == "gradient"``);
  * a short 135 strip (ratio ~2.1, inside the (2, 5) window) whose frames have
    3:2 geometry must stay on the 135 pipeline
    (``debug["mode"] in {"peak", "valley"}``);
  * an input with no usable signal keeps the legacy geometric fallback.

Red-state note: legacy ``should_use_medium_format`` is purely geometric, so
the long roll goes 135 (mode "peak") and the short strip goes 120
(mode "gradient"); both fail their mode assertions.  The ambiguous-input test
is a sentinel that is green on both old and new code.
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


def make_120_roll(frames=10, frame_w=480, gap_w=40, height=600,
                  film_top=60, film_bottom=540, seed=1):
    """10-frame 6x6 roll: regular narrow gaps, no sprocket holes, ratio ~8.6."""
    width = frames * frame_w + (frames - 1) * gap_w
    rng = np.random.default_rng(seed)
    img = np.full((height, width), 30, dtype=np.uint8)
    x = 0
    for k in range(frames):
        img[film_top:film_bottom, x:x + frame_w] = (
            100 + rng.integers(-30, 31, (film_bottom - film_top, frame_w))
        )
        x += frame_w
        if k < frames - 1:
            img[film_top:film_bottom, x:x + gap_w] = (
                225 + rng.integers(-3, 4, (film_bottom - film_top, gap_w))
            )
            x += gap_w
    return img


def make_135_short(frames=2, frame_w=600, gap_w=60, height=600,
                   film_top=100, film_bottom=500, seed=1):
    """2-frame 135 strip: 3:2 frames, wide bright gaps, ratio ~2.1."""
    width = frames * frame_w + (frames - 1) * gap_w
    rng = np.random.default_rng(seed)
    img = np.full((height, width), 30, dtype=np.uint8)
    x = 0
    for k in range(frames):
        img[film_top:film_bottom, x:x + frame_w] = (
            100 + rng.integers(-30, 31, (film_bottom - film_top, frame_w))
        )
        x += frame_w
        if k < frames - 1:
            img[film_top:film_bottom, x:x + gap_w] = (
                230 + rng.integers(-3, 4, (film_bottom - film_top, gap_w))
            )
            x += gap_w
    return img


def analyze_auto(img):
    """Route through the public entry point with no format and no frame count —
    the object under test is the automatic routing itself."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "strip.tif"
        Image.fromarray(img).save(path)
        return analyze_image(
            str(path), expected_frames=0, original_path=str(path), aspect_ratio=None
        )


class RoutingSignalFeatureTests(unittest.TestCase):
    def test_long_120_roll_not_misrouted_to_135(self):
        result = analyze_auto(make_120_roll())
        debug = result.get("debug", {})
        self.assertEqual(
            debug.get("mode"), "gradient",
            f"10-frame 6x6 roll routed to {debug.get('mode')!r} "
            f"(routeReason={debug.get('routeReason')!r}); signal features must "
            f"override the raw ~8.6 aspect ratio",
        )
        self.assertEqual(result.get("frameCount"), 10, result.get("error"))

    def test_short_135_strip_not_misrouted_to_120(self):
        result = analyze_auto(make_135_short())
        debug = result.get("debug", {})
        self.assertIn(
            debug.get("mode"), ("peak", "valley"),
            f"2-frame 135 strip routed to {debug.get('mode')!r} "
            f"(routeReason={debug.get('routeReason')!r}); 3:2 frame geometry "
            f"must override the ~2.1 image ratio that lands in the 120 window",
        )

    def test_ambiguous_signal_keeps_geometry_fallback(self):
        # Sentinel: featureless uniform gray, ratio 3.0 (inside the (2, 5)
        # window).  No signal feature can fire, so the legacy geometric
        # fallback to the 120 pipeline must be preserved.  Green before and
        # after P1-5.
        img = np.full((600, 1800), 128, dtype=np.uint8)
        result = analyze_auto(img)
        self.assertEqual(
            result.get("debug", {}).get("mode"), "gradient",
            f"ambiguous input lost the geometric 120 fallback: "
            f"{result.get('debug', {}).get('mode')!r}",
        )


if __name__ == "__main__":
    unittest.main()
