"""P1-2 contract tests: three-band consensus edge detection for the 135 pipeline.

Target behavior (not yet implemented):
  The 135 pipeline generalises the 120-only ``_refine_120_gap_edges_multiband``
  idea: gap edges are located independently in three cross-axis bands of the
  film strip and combined by median consensus, so an artefact present in only
  one band (a scratch, a hair, a local stain) cannot move the final edge.

Red-state note: the legacy 135 path uses a single full-height mean projection,
so the scratch in the top band drags gap3's right edge ~23 px inward and the
test fails on the <=10 px assertion.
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
SCRATCH_LEVEL = 40
SCRATCH_WIDTH = 8
SCRATCH_OFFSET_FROM_TRUE_RE = 30  # scratch sits 30 px left of gap3's true right edge


def make_strip_with_scratch():
    """Horizontal 135 strip; gap3 carries a dark vertical scratch that exists
    only in the top third of the film band (rows FILM_TOP..FILM_TOP+133).

    Legacy full-height mean projection: the scratch (level 40 vs gap plateau
    ~230) pulls the column mean down and the plateau walk bails ~23 px early.
    Band consensus: two clean bands outvote the scratched one.
    """
    width = FRAMES * FRAME_W + (FRAMES - 1) * GAP_W
    rng = np.random.default_rng(1)
    img = np.full((HEIGHT, width), 30, dtype=np.uint8)
    gaps = []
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
            gaps.append((x, x + GAP_W))
            x += GAP_W
    band_end = FILM_TOP + (FILM_BOTTOM - FILM_TOP) // 3
    true_re = gaps[2][1]
    sx = true_re - SCRATCH_OFFSET_FROM_TRUE_RE
    img[FILM_TOP:band_end, sx - SCRATCH_WIDTH // 2:sx + SCRATCH_WIDTH // 2] = SCRATCH_LEVEL
    return img, gaps


class MultibandConsensus135Tests(unittest.TestCase):
    def test_small_previews_keep_ordered_cross_edges(self):
        strip = Image.fromarray(make_strip_with_scratch()[0])
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "窄 135.tif")
            for height in (16, 24, 32):
                preview = strip.resize((9 * height, height))
                for vertical in (False, True):
                    with self.subTest(height=height, vertical=vertical):
                        image = preview.transpose(Image.Transpose.ROTATE_90) if vertical else preview
                        image.save(path)
                        result = analyze_image(
                            path, expected_frames=FRAMES, original_path=path,
                            aspect_ratio=1.5, film_format="35mm",
                        )
                        near, far = result["debug"]["longEdges"]
                        self.assertTrue(0 <= near < far <= height, (near, far))

    def test_scratch_in_one_band_does_not_move_edge(self):
        img, gaps = make_strip_with_scratch()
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
        le, re = gap_edges[2]
        true_le, true_re = gaps[2]
        self.assertLessEqual(
            abs(re - true_re), 10,
            f"gap3 right edge {re} moved by the single-band scratch "
            f"(truth {true_re}); left edge {le} (truth {true_le})",
        )


if __name__ == "__main__":
    unittest.main()
