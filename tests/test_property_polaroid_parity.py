"""Property tests: API instant-crop rotation/size parity with crop_and_save.

Synthetic polaroid cards (thick bottom border, bright photo content that
merges into a border) are rotated in all four directions.  For every case the
HTTP-API path (``filmcrop.api._crop_instant_frames``) must produce exactly
the same rotation and output size as the desktop export path
(``filmcrop.export.crop_and_save``).  The API path previously used
``bottom_border_rotation`` (photo-box margins only) while crop_and_save uses
``best_border_rotation`` (measured border cross-checked against the photo
box), so bright photo content at a card edge made the two disagree.
"""

import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import cv2
from hypothesis import given, settings
from hypothesis import strategies as st
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "APP"))

from filmcrop import api
from filmcrop.export import crop_and_save
from negativecutter_core.polaroid import quad_output_size, rectify_card


def _make_card(photo_bright_top=False):
    """Upright card: white border, wide at the bottom, dark photo inside.

    With ``photo_bright_top`` the top rows of the photo are white-bright, so
    a naive measured top border leaks into the photo while the photo box
    still reports the true (wide bottom) margin.
    """
    card = np.full((300, 220, 3), 120, np.uint8)
    card[:24] = 245
    card[:, :20] = 245
    card[:, 200:] = 245
    card[190:] = 245
    if photo_bright_top:
        card[24:110] = 245
    card[24:190, 20:200] = np.where(
        (card[24:190, 20:200] == 245), card[24:190, 20:200], 120)
    if photo_bright_top:
        card[24:110, 20:200] = 245
    return card


def _frame_for(card_arr, k):
    """Rotate the card by k (np.rot90) and build corners/photoBox in the
    rotated image's coordinate space, canvas padded so the quad is inset."""
    rotated = np.rot90(card_arr, k)
    h, w = rotated.shape[:2]
    pad = 30
    canvas = np.full((h + 2 * pad, w + 2 * pad, 3), 25, np.uint8)
    canvas[pad:pad + h, pad:pad + w] = rotated
    corners = np.array([[pad, pad], [pad + w - 1, pad],
                        [pad + w - 1, pad + h - 1], [pad, pad + h - 1]], float)
    # Photo box in upright-card coordinates, warped through the rotation is
    # awkward; instead compute it directly in the rotated frame: take the
    # upright photo rect, rotate its corners with the same np.rot90 mapping.
    photo = np.array([[20, 24], [200, 24], [200, 190], [20, 190]], float)
    photo_rot = []
    for x, y in photo:
        if k == 0:
            rx, ry = x, y
        elif k == 1:
            rx, ry = y, w - 1 - x
        elif k == 2:
            rx, ry = w - 1 - x, h - 1 - y
        else:
            rx, ry = h - 1 - y, x
        photo_rot.append([rx + pad, ry + pad])
    return canvas, corners.tolist(), photo_rot


def _run_both(canvas, corners, photo_box, tmp):
    src = Path(tmp) / "card.png"
    Image.fromarray(cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB)).save(src)
    frame = {"index": 1, "corners": corners, "photoBox": photo_box,
             "cropTarget": "card"}
    api_dir = Path(tmp) / "api_out"
    export_dir = Path(tmp) / "export_out"
    api_paths = api._crop_instant_frames(str(src), [dict(frame)], str(api_dir), "png", 95)
    export_paths = crop_and_save(str(src), [dict(frame)], str(export_dir),
                                  fmt="png", quality=95)
    if not api_paths or not export_paths:
        return None, None
    with Image.open(api_paths[0]) as im:
        api_arr = np.array(im.convert("RGB"))
    with Image.open(export_paths[0]) as im:
        export_arr = np.array(im.convert("RGB"))
    return api_arr, export_arr


class PolaroidParityPropertyTests(unittest.TestCase):
    def test_crossed_order_keeps_export_pixels(self):
        canvas, corners, photo = _frame_for(_make_card(), 0)
        crossed = [corners[i] for i in (0, 2, 1, 3)]
        with tempfile.TemporaryDirectory() as tmp:
            reference, _ = _run_both(canvas, corners, photo, tmp)
            for actual in _run_both(canvas, crossed, photo, tmp):
                np.testing.assert_array_equal(actual, reference)

    def test_invalid_card_geometry_is_rejected(self):
        for points in (
            [[0, 0], [10, 0], [2, 2], [0, 10]],
            [[0, 0], [10, 0], [10, 0], [0, 10]],
            [[0, 0], [5, 0], [10, 0], [0, 10]],
        ):
            quad = np.asarray(points, dtype=float)
            with self.subTest(points=points), self.assertRaises(ValueError):
                quad_output_size(quad)
            with self.subTest(warp=points), self.assertRaises(ValueError):
                rectify_card(_make_card(), quad, 10, 10)

    @given(
        k=st.integers(min_value=0, max_value=3),
        bright=st.booleans(),
    )
    @settings(max_examples=16, deadline=None)
    def test_api_and_export_paths_agree(self, k, bright):
        card = _make_card(photo_bright_top=bright)
        canvas, corners, photo_box = _frame_for(card, k)
        with tempfile.TemporaryDirectory() as tmp:
            api_arr, export_arr = _run_both(canvas, corners, photo_box, tmp)
        self.assertIsNotNone(api_arr)
        self.assertIsNotNone(export_arr)
        self.assertEqual(api_arr.shape, export_arr.shape)
        self.assertTrue(
            np.array_equal(api_arr, export_arr),
            f"k={k} bright={bright}: shapes {api_arr.shape} vs {export_arr.shape}")

    def test_all_four_rotations_agree(self):
        for bright in (False, True):
            for k in range(4):
                card = _make_card(photo_bright_top=bright)
                canvas, corners, photo_box = _frame_for(card, k)
                with tempfile.TemporaryDirectory() as tmp:
                    api_arr, export_arr = _run_both(canvas, corners, photo_box, tmp)
                self.assertIsNotNone(api_arr, f"k={k} bright={bright}")
                self.assertEqual(api_arr.shape, export_arr.shape,
                                 f"k={k} bright={bright}")
                self.assertTrue(np.array_equal(api_arr, export_arr),
                                f"k={k} bright={bright}")


if __name__ == "__main__":
    unittest.main()
