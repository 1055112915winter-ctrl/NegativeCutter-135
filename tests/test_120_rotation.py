"""P1-4 contract tests: rotation estimation for the 120 pipeline.

Target behavior (not yet implemented):
  ``analyze_image_120`` estimates strip skew (e.g. by cross-correlating gap
  positions between two cross-axis bands, reusing the 135
  ``estimate_rotation_with_diagnostics`` approach) and returns it as
  ``cropAngle`` instead of the hard-coded 0.0.

Sign convention (empirically pinned against the shared estimator):
  PIL ``rotate(+1.5)`` shifts the bottom band's gap centres RIGHT relative
  to the top band, giving a positive offset; the correcting ``cropAngle``
  is therefore ~= +1.5.  (The original derivation assumed CCW shifts the
  bottom left and expected -1.5; end-to-end measurement on the shared
  ``estimate_rotation_with_diagnostics`` — the same call the 135 pipeline
  makes — shows the opposite, so this assertion follows the estimator.)

Red-state note: legacy ``analyze_image_120`` returns ``"cropAngle": 0.0``
unconditionally, so the rotated test fails with |0.0 - 1.5| = 1.5 > 0.5.
"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from negativecutter_core.detector import analyze_image, analyze_image_120


FRAMES = 4
FRAME_W = 480
GAP_W = 40
HEIGHT = 600
FILM_TOP = 60
FILM_BOTTOM = 540
ROTATION_DEG = 1.5


def make_120_strip():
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
                225 + rng.integers(-3, 4, (FILM_BOTTOM - FILM_TOP, GAP_W))
            )
            x += GAP_W
    return img


def analyze(img):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "strip.tif"
        Image.fromarray(img).save(path)
        return analyze_image_120(str(path), original_path=str(path), film_format="6x6")


def rotated(img, deg):
    im = Image.fromarray(img)
    edge = int(np.median(img))
    return np.array(im.rotate(deg, resample=Image.BILINEAR, expand=False, fillcolor=edge))


class MediumFormatRotationTests(unittest.TestCase):
    def test_explicit_120_decodes_each_distinct_path_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            full = str(Path(tmp) / "原图 120.tif")
            thumb = str(Path(tmp) / "缩略 图.tif")
            image = Image.fromarray(rotated(make_120_strip(), ROTATION_DEG))
            image.save(full)
            image.resize((image.width // 2, image.height // 2)).save(thumb)
            for source, original, paths in (
                (full, full, [full]), (full, None, [full]), (thumb, full, [thumb, full])
            ):
                with self.subTest(paths=paths, original=original):
                    with patch.object(Image, "open", wraps=Image.open) as opened:
                        result = analyze_image(source, expected_frames=0,
                                               original_path=original, film_format="6x6")
                    self.assertEqual(result["frameCount"], FRAMES)
                    self.assertAlmostEqual(result["cropAngle"], ROTATION_DEG, delta=0.5)
                    self.assertEqual([c.args[0] for c in opened.call_args_list], paths)

    def test_auto_120_reuses_unstretched_pixels(self):
        strip = rotated(make_120_strip(), ROTATION_DEG)
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "自动 120.tif")
            for pixels in (strip, strip.astype(np.uint16) * 211, np.repeat(strip[..., None], 3, axis=2)):
                with self.subTest(dtype=pixels.dtype, ndim=pixels.ndim):
                    Image.fromarray(pixels).save(path)
                    expected = analyze_image_120(path, original_path=path)
                    with patch.object(Image, "open", wraps=Image.open) as opened:
                        actual = analyze_image(path, expected_frames=0, original_path=path,
                                               aspect_ratio=None)
                    self.assertEqual(actual["frames"], expected["frames"])
                    self.assertEqual(actual["cropAngle"], expected["cropAngle"])
                    self.assertEqual(actual["debug"]["gapEdges"], expected["debug"]["gapEdges"])
                    opened.assert_called_once_with(path)

    def test_small_preview_keeps_positive_120_gaps(self):
        with tempfile.TemporaryDirectory() as tmp:
            full = str(Path(tmp) / "原图 120.tif")
            thumb = str(Path(tmp) / "预览 120.tif")
            image = Image.fromarray(make_120_strip())
            image.save(full)
            for width in range(2 * FRAMES - 1, 16):
                with self.subTest(width=width):
                    image.resize((width, 3)).save(thumb)
                    result = analyze_image_120(thumb, original_path=full, film_format="6x6")
                    gaps = result["debug"]["gapEdges"]
                    self.assertEqual(len(gaps), FRAMES - 1)
                    last = 0
                    for left, right in gaps:
                        self.assertLess(last, left)
                        self.assertLess(left, right)
                        last = right
                    self.assertLess(last, width)

    def test_rotated_120_strip_angle_estimated(self):
        result = analyze(rotated(make_120_strip(), ROTATION_DEG))
        self.assertEqual(result.get("frameCount"), FRAMES, result.get("error"))
        crop_angle = result.get("cropAngle", 0.0)
        self.assertLessEqual(
            abs(crop_angle - ROTATION_DEG), 0.5,
            f"cropAngle {crop_angle} does not track the +{ROTATION_DEG} deg "
            f"rotation (expected ~= {ROTATION_DEG} per the shared estimator's "
            f"sign convention)",
        )

    def test_unrotated_stays_near_zero(self):
        # Sentinel: a straight strip must not gain a phantom angle.  Green on
        # legacy code (constant 0.0) and must stay green once P1-4 lands.
        result = analyze(make_120_strip())
        self.assertEqual(result.get("frameCount"), FRAMES, result.get("error"))
        self.assertLessEqual(
            abs(result.get("cropAngle", 0.0)), 0.3,
            f"unrotated strip got cropAngle {result.get('cropAngle')}",
        )


if __name__ == "__main__":
    unittest.main()
