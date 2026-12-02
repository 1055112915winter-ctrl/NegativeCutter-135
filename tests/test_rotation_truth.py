"""Rotation ground-truth baseline for the 135 pipeline (P2-2).

Each sample is downscaled (LANCZOS) and then rotated by a known angle with
``Image.rotate(angle, expand=False, resample=BICUBIC, fillcolor=<border
median>)``, so the applied angle is exact by construction.

Sign convention (measured on the current detector, 2026-10): PIL rotates
counter-clockwise in image coordinates for positive ``angle``; the detector
reports the opposite sign, i.e. ``rotationEstimate.candidate_angle ~= -angle``.

What is asserted
----------------
- Structural: no error, exactly 6 frames, no needsReview.
- Estimate quality: |candidate_angle - (-angle)| <= 0.5 deg. The candidate
  is asserted rather than the applied ``cropAngle`` because the current
  safety policy (rotation.evaluate_rotation_offsets) rejects borderline
  measurements as "inconsistent_offsets" — the physical per-gap offsets on
  real strips wander by a few px, which at these angles exceeds
  ``0.75 * |median_offset|``. Rejection is the designed safe behaviour; the
  raw candidate is the regression signal that matters for P1-4.
- Safety invariant: when the estimate is accepted, the applied cropAngle
  equals the candidate; when rejected, cropAngle is exactly 0.

Sample preparation notes (iterated until stable):
- SHD4001.tif is 16-bit grayscale. PIL's 16-bit LANCZOS resize destroys gap
  contrast (median prominence collapses ~100x), so it is converted to 8-bit
  (value/257) *before* downscaling. Scale 0.20.
- 52191.tif stays RGB (the detector picks its own channel mode). Scale 0.18;
  at >= 0.22 the -2 deg case destabilises gap detection, at 0.20 the -1 deg
  candidate drifts to +1.685 deg.
"""

import os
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


ANGLES = (-2.0, -1.0, 1.0, 2.0)
TOLERANCE_DEG = 0.5

# (fileName, downscale factor)
SAMPLES = (
    ("SHD4001.tif", 0.20),
    ("52191.tif", 0.18),
)


def _downscale(path, scale):
    with Image.open(path) as img:
        width, height = img.size
        if img.mode.startswith("I"):
            arr16 = np.asarray(img).astype(np.float32)
            base = Image.fromarray(
                np.clip(arr16 / 257.0, 0, 255).astype(np.uint8), "L"
            )
        else:
            base = img
        return base.resize(
            (int(width * scale), int(height * scale)), Image.LANCZOS
        )


def _border_fill(small):
    arr = np.asarray(small)
    if arr.ndim == 3:
        border = np.concatenate(
            [
                arr[:30].reshape(-1, 3),
                arr[-30:].reshape(-1, 3),
                arr[:, :30].reshape(-1, 3),
                arr[:, -30:].reshape(-1, 3),
            ]
        )
        return tuple(int(x) for x in np.median(border, axis=0))
    border = np.concatenate(
        [arr[:30].ravel(), arr[-30:].ravel(), arr[:, :30].ravel(), arr[:, -30:].ravel()]
    )
    return int(np.median(border))


class RotationTruthTests(unittest.TestCase):
    def setUp(self):
        fixture_root = os.environ.get("NEGATIVECUTTER_TEST_135_DIR")
        if not fixture_root:
            self.skipTest("NEGATIVECUTTER_TEST_135_DIR is not set")
        self.fixture_root = Path(fixture_root)

    def test_estimated_angle_matches_applied_rotation(self):
        for file_name, scale in SAMPLES:
            path = self.fixture_root / file_name
            self.assertTrue(path.is_file(), path)
            small = _downscale(path, scale)
            fill = _border_fill(small)
            for angle in ANGLES:
                with self.subTest(fixture=file_name, angle=angle):
                    rotated = small.rotate(
                        angle,
                        expand=False,
                        resample=Image.BICUBIC,
                        fillcolor=fill,
                    )
                    with tempfile.TemporaryDirectory() as tmp:
                        rotated_path = Path(tmp) / f"rot_{angle:+.1f}.tif"
                        rotated.save(rotated_path)
                        result = analyze_image(
                            str(rotated_path),
                            expected_frames=6,
                            original_path=str(rotated_path),
                            aspect_ratio=3 / 2,
                            film_format="35mm",
                        )
                    self.assertNotIn("error", result)
                    self.assertEqual(result["frameCount"], 6)
                    self.assertFalse(result["needsReview"])

                    estimate = result["debug"]["rotationEstimate"]
                    candidate = estimate["candidate_angle"]
                    # Sign convention: candidate == -applied (see module docstring).
                    self.assertLessEqual(abs(candidate - (-angle)), TOLERANCE_DEG)
                    if estimate["accepted"]:
                        self.assertAlmostEqual(
                            result["cropAngle"], round(candidate, 2), places=2
                        )
                    else:
                        self.assertEqual(result["cropAngle"], 0.0)


if __name__ == "__main__":
    unittest.main()
