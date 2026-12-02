"""P0-4 contract tests: frame-count limits and explicit failure signalling.

Target behavior (not yet implemented):
  135 auto-detection enumerates up to 12 frames (was 8); 120 takes its
  enumeration ceiling from the format registry (frames_per_roll); a new
  frames_per_roll field exists on every 120 FILM_FORMATS entry; and
  _auto_detect_frames returns a third, boolean failure flag instead of
  silently falling back to 6 frames.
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

from negativecutter_core.detector import (
    _auto_detect_frames,
    analyze_image,
    analyze_image_120,
)
from negativecutter_core.formats import FILM_FORMATS


def make_135_strip(frames, frame_w=600, gap_w=60, gap_level=230,
                   content_mean=100, noise=30, height=600,
                   film_top=100, film_bottom=500, seed=1):
    """Horizontal 135 strip: textured mid-gray frames, bright gaps with
    slight texture (strict local maxima for peak matching), dark surround."""
    width = frames * frame_w + (frames - 1) * gap_w
    rng = np.random.default_rng(seed)
    img = np.full((height, width), 30, dtype=np.uint8)
    x = 0
    for k in range(frames):
        block = content_mean + rng.integers(
            -noise, noise + 1, (film_bottom - film_top, frame_w)
        )
        img[film_top:film_bottom, x:x + frame_w] = block
        x += frame_w
        if k < frames - 1:
            gap = gap_level + rng.integers(-3, 4, (film_bottom - film_top, gap_w))
            img[film_top:film_bottom, x:x + gap_w] = gap
            x += gap_w
    return img


def analyze_135(img, expected_frames):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "strip.tif"
        Image.fromarray(img).save(path)
        return analyze_image(
            str(path),
            expected_frames=expected_frames,
            original_path=str(path),
            aspect_ratio=3 / 2,
            film_format="35mm",
        )


def smooth_projection(frames=6, size=6000):
    """Clean synthetic brightness projection for _auto_detect_frames."""
    rng = np.random.default_rng(2)
    proj = 0.45 + rng.uniform(-0.02, 0.02, size)
    step = size / frames
    for k in range(1, frames):
        c = int(round(k * step))
        proj[c - 30:c + 30] = 0.90
    return proj


class FrameCount135Tests(unittest.TestCase):
    def test_135_eleven_frames_auto(self):
        # 11 is prime, so no sub-harmonic configuration can alias onto the
        # true grid; only a raised enumeration ceiling can find it.
        img = make_135_strip(frames=11)
        result = analyze_135(img, expected_frames=0)
        auto_n = result.get("debug", {}).get("autoDetectedFrames")
        self.assertEqual(
            result.get("frameCount"),
            11,
            f"auto-detected {auto_n} frames (needsReview="
            f"{result.get('needsReview')}); the 135 enumeration ceiling "
            f"must reach 12",
        )
        self.assertFalse(result.get("needsReview", True))

    def test_blank_image_needs_review(self):
        # Sentinel: a featureless frame must never yield confident crops,
        # before and after the change.
        img = np.full((600, 1200), 128, dtype=np.uint8)
        result = analyze_135(img, expected_frames=0)
        self.assertTrue(result.get("needsReview", False))


class AutoDetectContractTests(unittest.TestCase):
    def test_auto_detect_returns_failure_flag(self):
        proj = smooth_projection()
        result = _auto_detect_frames(proj, len(proj), 0.5)
        self.assertIsInstance(result, tuple)
        self.assertEqual(len(result), 3,
                         "_auto_detect_frames must return "
                         "(best_frames, best_result, failed)")
        self.assertIsInstance(result[2], bool)


class RegistryFramesPerRollTests(unittest.TestCase):
    def test_registry_frames_per_roll(self):
        expected = {"645": 16, "6x6": 12, "6x7": 10, "6x8": 9, "6x9": 8}
        for code, frames in expected.items():
            with self.subTest(code=code):
                spec = FILM_FORMATS[code]
                self.assertEqual(getattr(spec, "frames_per_roll", None), frames)


class FrameCount120Tests(unittest.TestCase):
    def test_120_count_from_registry(self):
        # 8 frames of 6x9 (3:2): the legacy enumeration stops at 6; the
        # registry ceiling for 6x9 (8) must make the true count reachable.
        frames, frame_w, gap_w = 8, 600, 80
        width = frames * frame_w + (frames - 1) * gap_w
        rng = np.random.default_rng(4)
        img = np.full((500, width), 30, dtype=np.uint8)
        x = 0
        for k in range(frames):
            img[50:450, x:x + frame_w] = 100 + rng.integers(-30, 31, (400, frame_w))
            x += frame_w
            if k < frames - 1:
                img[50:450, x:x + gap_w] = 230
                x += gap_w
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "strip.tif"
            Image.fromarray(img).save(path)
            result = analyze_image_120(
                str(path), original_path=str(path), film_format="6x9"
            )
        self.assertEqual(result.get("frameCount"), 8)


if __name__ == "__main__":
    unittest.main()
