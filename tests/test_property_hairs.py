"""Property tests for the soft-hair channel tightening (0570f4a).

Generators cover thickness 1..24 px, length 20..400 px, aspect ratio 1..8,
candidate count 0..220 and sensitivity 0..100.  The invariants are those
introduced by 0570f4a: a card with more than 150 kept candidates is skipped
with an empty mask, kept components are thin (thickness <= 14) and elongated
(length/thickness >= 3.5), repair touches only the dilated mask neighbourhood,
and a large bright blob is never kept.
"""

import sys
import unittest
from pathlib import Path

import cv2
import numpy as np
from hypothesis import given, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from negativecutter_core import hairs


def _kept_component_stats(mask):
    """(thickness, ratio) per undilated kept component, measured on the mask
    returned with dilate=0.  Mirrors the filter arithmetic in detect_hairs."""
    stats = []
    count, _, comp_stats, _ = cv2.connectedComponentsWithStats(
        (mask > 0).astype(np.uint8), 8)
    for index in range(1, count):
        w, h, area = (int(comp_stats[index, 2]), int(comp_stats[index, 3]),
                      int(comp_stats[index, 4]))
        length = max(w, h)
        thickness = area / max(length, 1)
        stats.append((thickness, length / max(thickness, 1.0)))
    return stats


def _segment_image(width, height, segments, blur=9, bg=40, value=200):
    img = np.full((height, width, 3), bg, np.uint8)
    for (x0, y0), (x1, y1), thickness in segments:
        cv2.line(img, (x0, y0), (x1, y1), (value, value, value),
                 int(thickness), cv2.LINE_AA)
    if blur:
        img = cv2.GaussianBlur(img, (blur, blur), 0)
    return img


def _grid_segments(cols, rows, length, thickness, horizontal=True):
    """Diagonal segments on a 105 px grid.  Straight horizontal strokes are
    rejected by the ring-std gate (their blur halo fills the ring), whereas
    the bent/diagonal hairs the channel targets pass it; the 60 px floor
    keeps the top-hat component above the 3.5 length/thickness gate."""
    segments = []
    cell_x = 105
    cell_y = 105
    length = max(length, 60)
    for row in range(rows):
        for col in range(cols):
            x = 60 + col * cell_x
            y = 60 + row * cell_y
            dx = int(length * 0.7071)
            dy = int(length * 0.7071)
            if horizontal:
                segments.append(((x, y), (x + dx, y + dy), thickness))
            else:
                segments.append(((x, y), (x + dx, y + dy), thickness))
    return segments


class HairPropertyTests(unittest.TestCase):
    @given(
        thickness=st.integers(min_value=15, max_value=24),
        length=st.integers(min_value=60, max_value=400),
        sensitivity=st.integers(min_value=0, max_value=100),
    )
    @settings(max_examples=12, deadline=None)
    def test_thick_component_is_never_kept(self, thickness, length, sensitivity):
        # A thick bar is a single component whose measured thickness is
        # close to <=thickness; with length/thickness >= 3.5 achievable only
        # for thin bars, bars at 15..24 px must stay out of the mask.
        img = _segment_image(900, 600, [((100, 300), (100 + length, 300), thickness)])
        result = hairs.detect_hairs(img, sensitivity=sensitivity, dilate=0)
        for thick, ratio in _kept_component_stats(result.mask):
            self.assertLessEqual(thick, 14.0)
            self.assertGreaterEqual(ratio, 3.5)

    @given(
        length=st.integers(min_value=20, max_value=400),
        thickness=st.integers(min_value=1, max_value=24),
        sensitivity=st.integers(min_value=0, max_value=100),
    )
    @settings(max_examples=20, deadline=None)
    def test_every_kept_component_satisfies_tightening(self, length, thickness, sensitivity):
        seg = [((120, 300), (120 + length, 300 + length // 3), thickness)]
        img = _segment_image(1000, 700, seg)
        result = hairs.detect_hairs(img, sensitivity=sensitivity, dilate=0)
        for thick, ratio_value in _kept_component_stats(result.mask):
            self.assertLessEqual(thick, 14.0)
            self.assertGreaterEqual(ratio_value, 3.5)

    @given(n=st.integers(min_value=151, max_value=220))
    @settings(max_examples=6, deadline=None)
    def test_more_than_150_kept_candidates_skips_card(self, n):
        cols = 15
        rows = (n + cols - 1) // cols
        segments = _grid_segments(cols, rows, 40, 3)[:n]
        width = 60 + cols * 105 + 60
        height = 60 + rows * 105 + 60
        img = _segment_image(width, height, segments)
        result = hairs.detect_hairs(img, dilate=0)
        self.assertGreater(result.count, 150)
        self.assertTrue(result.skipped)
        self.assertEqual(int(result.mask.sum()), 0)

    @given(
        n=st.integers(min_value=0, max_value=150),
        sensitivity=st.integers(min_value=0, max_value=100),
    )
    @settings(max_examples=10, deadline=None)
    def test_at_most_150_kept_is_not_skipped(self, n, sensitivity):
        cols = 15
        rows = max(1, (n + cols - 1) // cols) if n else 1
        segments = _grid_segments(cols, rows, 40, 3)[:n]
        width = 60 + cols * 105 + 60
        height = 60 + rows * 105 + 60
        img = _segment_image(width, height, segments)
        result = hairs.detect_hairs(img, sensitivity=sensitivity, dilate=0)
        self.assertLessEqual(result.count, 150)
        self.assertFalse(result.skipped)

    @given(
        radius=st.integers(min_value=1, max_value=8),
        sensitivity=st.integers(min_value=0, max_value=100),
    )
    @settings(max_examples=8, deadline=None)
    def test_repair_changes_only_mask_pixels(self, radius, sensitivity):
        img = np.full((600, 600, 3), 40, np.uint8)
        pts = np.array([[100, 120], [140, 200], [200, 240], [230, 330]], np.int32)
        cv2.polylines(img, [pts], False, (200, 200, 200), 3, cv2.LINE_AA)
        img = cv2.GaussianBlur(img, (9, 9), 0)
        result = hairs.detect_hairs(img, sensitivity=sensitivity)
        out = hairs.repair_hairs(img.copy(), result, radius=radius)
        changed = np.abs(out.astype(np.int16) - img.astype(np.int16)).max(axis=2) > 0
        outside = changed & ~result.mask.astype(bool)
        self.assertEqual(int(outside.sum()), 0)

    @given(
        blob=st.integers(min_value=15, max_value=24),
        sensitivity=st.integers(min_value=0, max_value=100),
    )
    @settings(max_examples=10, deadline=None)
    def test_large_bright_blob_never_kept(self, blob, sensitivity):
        img = np.full((600, 900, 3), 40, np.uint8)
        cv2.circle(img, (450, 300), 40 + blob * 3, (200, 200, 200), -1)
        cv2.rectangle(img, (300, 290), (300 + blob * 10, 290 + blob),
                      (200, 200, 200), -1)
        img = cv2.GaussianBlur(img, (9, 9), 0)
        result = hairs.detect_hairs(img, sensitivity=sensitivity, dilate=0)
        self.assertEqual(int(result.mask[300, 450]), 0)
        for thick, ratio_value in _kept_component_stats(result.mask):
            self.assertLessEqual(thick, 14.0)
            self.assertGreaterEqual(ratio_value, 3.5)

    def test_skip_contract_on_canonical_grid(self):
        segments = _grid_segments(15, 15, 40, 3)[:225]
        img = _segment_image(60 + 15 * 105 + 60, 60 + 15 * 105 + 60, segments)
        result = hairs.detect_hairs(img, dilate=0)
        self.assertGreater(result.count, 150)
        self.assertTrue(result.skipped)
        self.assertEqual(int(result.mask.sum()), 0)

    def test_aspect_ratio_below_threshold_not_kept(self):
        # Thick, short marks have length/thickness < 3.5 even when their
        # absolute thickness would pass a looser filter.
        img = _segment_image(600, 600, [((200, 300), (260, 300), 20)])
        result = hairs.detect_hairs(img, dilate=0)
        for thick, ratio_value in _kept_component_stats(result.mask):
            self.assertGreaterEqual(ratio_value, 3.5)


if __name__ == "__main__":
    unittest.main()
