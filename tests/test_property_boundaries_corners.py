"""Property tests for INV-1-P0 guards: find_boundaries and _order_corners.

Pinned contracts (M16):

* ``find_boundaries(arr, ef, size)`` never raises for ``ef <= 0`` or
  ``ef > size`` and always returns a strictly increasing list inside
  ``[0, size]``. Degenerate frame counts are clamped: ``ef <= 0`` behaves
  as a single frame (``[0, size]``); ``ef > size`` behaves as ``size``
  frames (``[0, 1, ..., size]``); ``size == 0`` returns ``[0]``. For sane
  inputs (``1 <= ef <= size``) the length is ``ef + 1`` as before. The
  public auto path (``expected_frames <= 0`` means auto-detect upstream)
  never reaches this function with ``ef <= 0``; clamping here only guards
  direct/API callers.

* ``_order_corners`` always returns the 4 input points exactly once, in
  cyclic (convex) order starting from the minimum-(x+y) corner, for any
  rotation — including the ~45 degree diamond where the old four-extremum
  search collapsed two corners onto one point.
"""

from __future__ import annotations

import itertools
import random
import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from negativecutter_core.detector import _find_local_peaks, find_boundaries
from negativecutter_core.polaroid import _order_corners, rectify_card


def _expected_len(ef, size):
    if size <= 0:
        return 1
    if ef <= 0:
        return 2
    return min(ef, size) + 1


class TestPlateauBoundaries(unittest.TestCase):
    def test_flat_gap_beats_weak_single_pixel_noise(self):
        for mode, sign in (("peak", 1), ("valley", -1)):
            for width in range(1, 17):
                with self.subTest(mode=mode, width=width):
                    signal = np.full(201, 0.5)
                    start = 100 - (width - 1) // 2
                    signal[start:start + width] += sign * 0.5
                    signal[113] += sign * 0.005
                    self.assertEqual(find_boundaries(signal, 2, 201, mode), [0, 100, 201])

    def test_only_interior_extrema_count(self):
        signal = np.array([4, 4, 0, 0, 2, 2, 3, 3, 3, 1, 2, 1, 1], dtype=np.uint8)
        self.assertEqual(_find_local_peaks(signal), [7, 10])
        self.assertEqual(_find_local_peaks(signal, "valley"), [2, 9])


class TestFindBoundariesProperty(unittest.TestCase):
    def _check(self, arr, ef, size, mode):
        bounds = find_boundaries(arr, ef, size, mode)
        self.assertEqual(len(bounds), _expected_len(ef, size),
                         f"ef={ef} size={size} mode={mode}: {bounds[:10]}...")
        self.assertEqual(bounds[0], 0)
        self.assertEqual(bounds[-1], size)
        for b in bounds:
            self.assertTrue(0 <= b <= size, f"out of bounds {b} size={size}")
        for a, b in zip(bounds, bounds[1:]):
            self.assertLess(a, b, f"not strictly increasing: {bounds}")

    def test_degenerate_ef_is_clamped_not_raised(self):
        arr = np.linspace(0.0, 1.0, 100)
        for ef in (0, -1, -3, -5):
            for mode in ("valley", "peak"):
                self._check(arr, ef, 100, mode)
                self.assertEqual(find_boundaries(arr, ef, 100, mode), [0, 100])

    def test_ef_above_size_clamps_to_unit_steps(self):
        arr = np.random.default_rng(7).random(50)
        bounds = find_boundaries(arr, 200, 50, "valley")
        self.assertEqual(bounds, list(range(51)))

    def test_size_zero_and_one(self):
        self.assertEqual(find_boundaries(np.array([]), 6, 0), [0])
        self.assertEqual(find_boundaries(np.array([]), 0, 0), [0])
        self.assertEqual(find_boundaries(np.array([0.5]), 5, 1), [0, 1])
        self.assertEqual(find_boundaries(np.array([0.5]), 0, 1), [0, 1])

    def test_sane_ef_unchanged_length(self):
        arr = np.random.default_rng(3).random(1000)
        for ef in (1, 2, 6, 36, 1000):
            self._check(arr, ef, 1000, "valley")
            self._check(arr, ef, 1000, "peak")

    def test_short_arr_clamped_to_len_without_raising(self):
        # P2-1: size may exceed len(arr); search windows clamp to len(arr)
        # but boundaries still follow the size contract.
        for mode in ("valley", "peak"):
            bounds = find_boundaries(np.zeros(10), 6, 100, mode)
            self.assertEqual(len(bounds), 7)
            self.assertEqual(bounds[0], 0)
            self.assertEqual(bounds[-1], 100)
            for a, b in zip(bounds, bounds[1:]):
                self.assertLess(a, b)
            bounds = find_boundaries(np.zeros(0), 6, 100, mode)
            self.assertEqual(bounds[-1], 100)
            for a, b in zip(bounds, bounds[1:]):
                self.assertLess(a, b)

    def test_nonfinite_ef_rejected_fractional_ef_truncated(self):
        # P2-2: non-finite expected_frames raise ValueError; finite floats
        # are truncated via int() (2.9 -> 2 frames).
        arr = np.random.default_rng(5).random(100)
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError):
                find_boundaries(arr, bad, 100)
        bounds = find_boundaries(arr, 2.9, 100)
        self.assertEqual(len(bounds), 3)
        self.assertEqual(bounds, find_boundaries(arr, 2, 100))

    def test_random_ef_size_property(self):
        rng = random.Random(20261212)
        for trial in range(400):
            ef = rng.randint(-5, 300)
            size = rng.randint(0, 5000)
            mode = rng.choice(("valley", "peak"))
            arr = np.random.default_rng(rng.randrange(1 << 30)).random(size)
            with self.subTest(trial=trial, ef=ef, size=size, mode=mode):
                self._check(arr, ef, size, mode)


def _rotated_rect_corners(cx, cy, w, h, angle_deg):
    th = np.radians(angle_deg)
    rot = np.array([[np.cos(th), -np.sin(th)], [np.sin(th), np.cos(th)]])
    local = np.array([[-w / 2, -h / 2], [w / 2, -h / 2],
                      [w / 2, h / 2], [-w / 2, h / 2]], dtype=np.float64)
    return local @ rot.T + [cx, cy]


def _cross_signs(quad):
    edges = np.roll(quad, -1, axis=0) - quad
    nxt = np.roll(edges, -1, axis=0)
    return edges[:, 0] * nxt[:, 1] - edges[:, 1] * nxt[:, 0]


def _shoelace_area(quad):
    x, y = quad[:, 0], quad[:, 1]
    return abs(float(np.dot(x, np.roll(y, -1)) - np.dot(np.roll(x, -1), y))) / 2.0


class TestOrderCornersProperty(unittest.TestCase):
    def _check(self, pts, w=None, h=None):
        ordered = _order_corners(np.asarray(pts, dtype=np.float64))
        self.assertEqual(ordered.shape, (4, 2))
        got = sorted(map(tuple, np.round(ordered, 9)))
        want = sorted(map(tuple, np.round(np.asarray(pts, dtype=np.float64), 9)))
        self.assertEqual(got, want, "must return each input point exactly once")
        self.assertEqual(len(set(map(tuple, ordered))), 4)
        crosses = _cross_signs(ordered)
        self.assertTrue(np.all(crosses > 1e-9) or np.all(crosses < -1e-9),
                        f"not strictly convex/cyclic: crosses={crosses}")
        # starts at the minimum-(x+y) corner (unique for these rectangles)
        s = ordered.sum(axis=1)
        self.assertEqual(int(np.argmin(s)), 0)
        if w is not None:
            self.assertAlmostEqual(_shoelace_area(ordered), w * h,
                                   delta=max(1e-6, 1e-6 * w * h))
        return ordered

    def test_diamond_all_permutations(self):
        diamond = [(10.0, 0.0), (20.0, 10.0), (10.0, 20.0), (0.0, 10.0)]
        for perm in itertools.permutations(diamond):
            # diamond diagonals are 20 and 20 -> area 200
            self._check(np.array(perm), w=20.0, h=10.0)

    def test_axis_aligned_and_steep_angles(self):
        for angle in (0, 44, 45, 46, 80, -44, -45, -46, -80, 90, 135, 179):
            pts = _rotated_rect_corners(300, 200, 220, 140, angle)
            with self.subTest(angle=angle):
                self._check(pts, w=220.0, h=140.0)

    def test_random_rotated_rectangles(self):
        rng = random.Random(1234)
        for trial in range(300):
            w = rng.uniform(5, 600)
            h = rng.uniform(5, 600)
            if abs(w - h) < 1.0:
                continue
            angle = rng.uniform(-180, 180)
            pts = _rotated_rect_corners(rng.uniform(-500, 2000),
                                        rng.uniform(-500, 2000), w, h, angle)
            rng.shuffle(pts.tolist())
            shuffled = pts[rng.sample(range(4), 4)]
            with self.subTest(trial=trial, angle=round(angle, 2)):
                self._check(shuffled, w=w, h=h)

    def test_rectify_card_diamond_is_not_degenerate(self):
        img = np.full((400, 400), 25, dtype=np.uint8)
        diamond = np.array([[200, 50], [350, 200], [200, 350], [50, 200]],
                           dtype=np.int32)
        import cv2
        cv2.fillPoly(img, [diamond], 240)
        shuffled = diamond[[2, 0, 3, 1]].astype(np.float64)
        ordered = _order_corners(shuffled)
        self.assertEqual(len(set(map(tuple, ordered))), 4)
        out = rectify_card(img, shuffled, 60, 60)
        self.assertEqual(out.shape, (60, 60))
        # A correct warp maps the whole output inside the bright diamond;
        # a collapsed/bowtie order would smear in dark background.
        self.assertGreater(float(out.mean()), 200.0)


if __name__ == "__main__":
    unittest.main()
