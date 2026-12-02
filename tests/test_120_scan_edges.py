"""P2-3 contract tests: 120 leader/trailer (片头片尾) exclusion.

Target behavior (not yet implemented):
  ``analyze_image_120`` detects the uniform bright leader before the first
  frame and the trailer after the last frame (the 135 pipeline already does
  this via ``_detect_scan_edge``) and clamps the outer frame edges to the real
  content extent instead of spanning the whole scan.

Red-state note: legacy 120 code never trims the scan axis — the leader/content
and content/trailer transitions are even picked up as extra gaps, so the strip
below is read as 6 frames spanning 0..2940 while the real 4-frame content
covers 500..2540.  All three assertions fail (frameCount 6 != 4, first frame
starts at 0, last frame ends at 2940).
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
FRAME_W = 480
GAP_W = 40
HEIGHT = 600
FILM_TOP = 60
FILM_BOTTOM = 540
LEADER = 500
TRAILER = 400
LEADER_LEVEL = 210   # uniform bright, close to gap brightness like real base


def make_strip_with_leader():
    content_w = FRAMES * FRAME_W + (FRAMES - 1) * GAP_W
    width = LEADER + content_w + TRAILER
    rng = np.random.default_rng(1)
    img = np.full((HEIGHT, width), 30, dtype=np.uint8)
    img[FILM_TOP:FILM_BOTTOM, LEADER:LEADER + content_w] = (
        100 + rng.integers(-30, 31, (FILM_BOTTOM - FILM_TOP, content_w))
    )
    img[FILM_TOP:FILM_BOTTOM, :LEADER] = LEADER_LEVEL
    img[FILM_TOP:FILM_BOTTOM, LEADER + content_w:] = LEADER_LEVEL
    x = LEADER
    for k in range(FRAMES):
        x += FRAME_W
        if k < FRAMES - 1:
            img[FILM_TOP:FILM_BOTTOM, x:x + GAP_W] = (
                225 + rng.integers(-3, 4, (FILM_BOTTOM - FILM_TOP, GAP_W))
            )
            x += GAP_W
    content_start = LEADER
    content_end = LEADER + content_w
    return img, content_start, content_end


class ScanEdge120Tests(unittest.TestCase):
    def test_leader_trailer_excluded(self):
        img, content_start, content_end = make_strip_with_leader()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "strip.tif"
            Image.fromarray(img).save(path)
            result = analyze_image_120(str(path), original_path=str(path), film_format="6x6")
        self.assertEqual(
            result.get("frameCount"), FRAMES,
            f"leader/trailer misread as frames: {result.get('frameCount')}",
        )
        frames = result["frames"]
        first_left = frames[0]["left"]
        last_right = frames[-1]["right"]
        self.assertLessEqual(
            abs(first_left - content_start), 40,
            f"first frame starts at {first_left}; real content starts at "
            f"{content_start} (500 px bright leader must be excluded)",
        )
        self.assertGreater(first_left, 0, "first frame still anchored at scan edge 0")
        self.assertLessEqual(
            abs(last_right - content_end), 40,
            f"last frame ends at {last_right}; real content ends at "
            f"{content_end} (400 px trailer must be excluded)",
        )


if __name__ == "__main__":
    unittest.main()
