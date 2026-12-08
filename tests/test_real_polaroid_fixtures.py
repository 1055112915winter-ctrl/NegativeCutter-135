"""Real instant-film regressions for mixed card/photo aspect ratios."""

import hashlib
import os
from pathlib import Path
import sys
import unittest

import cv2
import numpy as np


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "APP"))

from filmcrop.detector import analyze_image
from negativecutter_core.formats import format_aspect_ratio
from negativecutter_core.polaroid import _order_corners


MINI_SHA256 = "fba9ff06c6bdae94fd145373b90c7b1afddfbd9cf59871722c5f2311357733bf"
MIXED_SHA256 = "4c425ea04473a881b67fc0e390cce1de7bc1376c088ba16dd1e9114687361936"


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def photo_fractions(frame):
    """Return photo bounds as fractions in the detector's canonical card frame."""
    card = _order_corners(np.asarray(frame["corners"], dtype=np.float64))
    if np.linalg.norm(card[1] - card[0]) > np.linalg.norm(card[3] - card[0]):
        card = card[[1, 2, 3, 0]]
    dst = np.array(
        [[0, 0], [999, 0], [999, 999], [0, 999]], dtype=np.float32
    )
    transform = cv2.getPerspectiveTransform(card.astype(np.float32), dst)
    photo = np.asarray(frame["photoBox"], dtype=np.float32).reshape(1, 4, 2)
    pts = cv2.perspectiveTransform(photo, transform).reshape(4, 2) / 1000.0
    return {
        "left": float(pts[:, 0].min()),
        "right": float(pts[:, 0].max()),
        "top": float(pts[:, 1].min()),
        "bottom": float(pts[:, 1].max()),
    }


def photo_aspect(frame):
    pts = np.asarray(frame["photoBox"], dtype=np.float64)
    lengths = np.linalg.norm(np.roll(pts, -1, axis=0) - pts, axis=1)
    return float(max(lengths) / min(lengths))


class RealPolaroidFixtureTests(unittest.TestCase):
    def _analyze(self, environment, expected_sha256, expected_frames):
        value = os.environ.get(environment)
        if not value:
            self.skipTest(f"{environment} is not set")
        path = Path(value)
        self.assertTrue(path.is_file(), path)
        self.assertEqual(sha256(path), expected_sha256)
        result = analyze_image(
            str(path),
            expected_frames=0,
            aspect_ratio=format_aspect_ratio("instax"),
            include_review_frames=True,
            film_format="instax",
        )
        self.assertNotIn("error", result)
        self.assertFalse(result["needsReview"])
        self.assertEqual(result["frameCount"], expected_frames)
        self.assertEqual(result["debug"]["detectedWidth"], result["sourceWidth"])
        self.assertEqual(result["debug"]["detectedHeight"], result["sourceHeight"])
        for frame in result["frames"]:
            self.assertIsNotNone(frame["photoBox"])
        return result

    def test_reviewed_mini_photo_regions_stay_unchanged(self):
        result = self._analyze(
            "NEGATIVECUTTER_TEST_POLAROID_MINI", MINI_SHA256, 6
        )
        for frame in result["frames"]:
            with self.subTest(frame=frame["index"]):
                self.assertAlmostEqual(photo_aspect(frame), 62 / 46, delta=0.06)
                bounds = photo_fractions(frame)
                self.assertGreaterEqual(bounds["top"], 0.06)
                self.assertLessEqual(bounds["top"], 0.11)
                self.assertGreaterEqual(bounds["bottom"], 0.79)
                self.assertLessEqual(bounds["bottom"], 0.85)

    def test_mixed_square_and_wide_photo_regions_cover_reviewed_pixels(self):
        result = self._analyze(
            "NEGATIVECUTTER_TEST_POLAROID_MIXED", MIXED_SHA256, 4
        )
        frames = {frame["index"]: frame for frame in result["frames"]}

        # Frame 2 has a bright sky at its top edge. The old implementation
        # started at 13.7% of the card and extended below the measured photo.
        bright = photo_fractions(frames[2])
        self.assertGreaterEqual(bright["top"], 0.03)
        self.assertLessEqual(bright["top"], 0.08)
        self.assertGreaterEqual(bright["bottom"], 0.75)
        self.assertLessEqual(bright["bottom"], 0.84)

        # Frames 3 and 4 are wide photos inside square-ish outer cards. Their
        # measured ratio is about 1.52; forcing the square 1:1 prior cropped
        # the lower 35% of the image and forced incorrect equal side margins.
        for index in (3, 4):
            with self.subTest(frame=index):
                frame = frames[index]
                self.assertGreater(photo_aspect(frame), 1.35)
                self.assertLess(photo_aspect(frame), 1.70)
                bounds = photo_fractions(frame)
                self.assertGreater(bounds["left"], 0.15)
                self.assertLess(bounds["right"], 0.94)
                self.assertGreater(bounds["bottom"], 0.92)


if __name__ == "__main__":
    unittest.main()
