"""Unit tests for negativecutter_core.polaroid using synthetic scans."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np
import cv2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from negativecutter_core.polaroid import (
    PolaroidCard,
    _fill_missing_photo_boxes,
    best_border_rotation,
    bottom_border_rotation,
    detect_polaroid_cards,
    rectify_card,
    crop_polaroid_cards,
    _order_corners,
)

BG = 25
BORDER = 240
PHOTO = 70

# instax mini ratio 54 x 86 mm
CARD_W, CARD_H = 270, 430
BORDER_PX = 22
BOTTOM_PX = 62


def _make_card(angle_deg, size_scale=1.0):
    """Render one rotated card; return (image, true TL,TR,BR,BL corners)."""
    canvas = np.full((CARD_H, CARD_W), BORDER, dtype=np.uint8)
    canvas[BORDER_PX:CARD_H - BOTTOM_PX,
           BORDER_PX:CARD_W - BORDER_PX] = PHOTO
    pad = 160
    size = CARD_H + 2 * pad
    big = np.full((size, size), BG, dtype=np.uint8)
    off = pad + (size - 2 * pad - CARD_H) // 2
    big[off:off + CARD_H, off + (size - 2 * pad - CARD_W) // 2:
        off + (size - 2 * pad - CARD_W) // 2 + CARD_W] = canvas
    corners = np.array([
        [off + (size - 2 * pad - CARD_W) // 2, off],
        [off + (size - 2 * pad - CARD_W) // 2 + CARD_W - 1, off],
        [off + (size - 2 * pad - CARD_W) // 2 + CARD_W - 1, off + CARD_H - 1],
        [off + (size - 2 * pad - CARD_W) // 2, off + CARD_H - 1],
    ], dtype=np.float64)
    if size_scale != 1.0:
        big = cv2.resize(big, None, fx=size_scale, fy=size_scale,
                         interpolation=cv2.INTER_LINEAR)
        corners = corners * size_scale
        size = big.shape[0]
    m = cv2.getRotationMatrix2D((size / 2, size / 2), angle_deg, 1.0)
    rot = cv2.warpAffine(big, m, (size, size), borderValue=BG)
    ones = np.hstack([corners, np.ones((4, 1))])
    corners = (m @ ones.T).T
    return rot, corners


def _compose(cards, canvas_shape):
    """Paste rendered cards onto one scan canvas, returns (img, true corners)."""
    img = np.full(canvas_shape, BG, dtype=np.uint8)
    true = []
    for card_img, corners, pos in cards:
        y, x = pos
        h, w = card_img.shape
        region = img[y:y + h, x:x + w]
        img[y:y + h, x:x + w] = np.maximum(region, card_img)
        true.append(corners + [x, y])
    return img, true


class TestDetectPolaroidCards(unittest.TestCase):
    def _scan(self, angles=(3.0, -7.0)):
        rendered = [_make_card(a) for a in angles]
        cards = [(img, c, (40 + i * 780, 80))
                 for i, (img, c) in enumerate(rendered)]
        return _compose(cards, (40 + 780 * len(angles), 900))

    def test_detects_all_cards(self):
        img, _ = self._scan()
        dets = detect_polaroid_cards(img)
        self.assertEqual(len(dets), 2)

    def test_corner_accuracy(self):
        img, true = self._scan()
        dets = detect_polaroid_cards(img)
        for det, t in zip(dets, true):
            got = _order_corners(det.corners)
            want = _order_corners(t)
            err = np.linalg.norm(got - want, axis=1)
            self.assertLess(err.max(), 5.0, f"corner error {err}")

    def test_card_fields(self):
        img, true = self._scan(angles=(4.0,))
        (det,) = detect_polaroid_cards(img)
        self.assertEqual(det.corners.shape, (4, 2))
        self.assertEqual(det.corners.dtype, np.float64)
        expected_area = CARD_W * CARD_H
        self.assertAlmostEqual(det.area / expected_area, 1.0, delta=0.05)
        # magnitude of the tilt (sign follows image-coordinate convention)
        self.assertAlmostEqual(abs(det.angle_deg), 4.0, delta=2.0)
        self.assertGreater(det.confidence, 0.3)
        self.assertLessEqual(det.confidence, 1.0)

    def test_photo_corners_inside_card(self):
        img, true = self._scan(angles=(-5.0,))
        (det,) = detect_polaroid_cards(img)
        self.assertIsNotNone(det.photo_corners)
        self.assertEqual(det.photo_corners.shape, (4, 2))
        # photo quad must sit strictly inside the card quad
        card = _order_corners(det.corners)
        photo = _order_corners(det.photo_corners)
        cx, cy = card.mean(axis=0)
        for p in photo:
            d_card = np.hypot(*(card.mean(axis=0) - card[0]))
            d_photo = np.hypot(*(p - [cx, cy]))
            self.assertLess(d_photo, d_card)

    def test_area_filters(self):
        img, _ = self._scan()
        # nothing can pass when the minimum area exceeds the whole image
        self.assertEqual(
            detect_polaroid_cards(img, min_area_ratio=2.0), [])
        # nothing when max area is below every card
        self.assertEqual(
            detect_polaroid_cards(img, max_area_ratio=1e-6), [])

    def test_no_cards_on_blank(self):
        img = np.full((800, 600), BG, dtype=np.uint8)
        self.assertEqual(detect_polaroid_cards(img), [])

    def test_color_input_and_max_dim_mapping(self):
        img, true = self._scan()
        color = np.stack([img] * 3, axis=-1)
        dets = detect_polaroid_cards(color, max_dim=400)
        self.assertEqual(len(dets), 2)
        got = _order_corners(dets[0].corners)
        want = _order_corners(true[0])
        self.assertLess(np.linalg.norm(got - want, axis=1).max(), 30.0)

    def test_rejects_non_card_aspect(self):
        # a square bright blob is not a card
        img = np.full((800, 800), BG, dtype=np.uint8)
        cv2.rectangle(img, (250, 250), (550, 550), BORDER, -1)
        self.assertEqual(detect_polaroid_cards(img), [])


class TestRectifyAndCrop(unittest.TestCase):
    def test_rectify_card_output_size(self):
        img, true = self._scan_like()
        out = rectify_card(img, true, 100, 200)
        self.assertEqual(out.shape, (200, 100))

    def _scan_like(self):
        rendered, corners = _make_card(6.0)
        canvas, true = _compose([(rendered, corners, (100, 100))], (900, 900))
        return canvas, true[0]

    def test_crop_card_target(self):
        canvas, _ = _compose([_make_card(6.0) + (0,)][0:0] or
                             [(c, k, (100, 100)) for c, k in [_make_card(6.0)]],
                             (900, 900))
        crops = crop_polaroid_cards(canvas, target="card")
        self.assertEqual(len(crops), 1)
        out = crops[0]["image"]
        self.assertIsInstance(crops[0]["card"], PolaroidCard)
        h, w = out.shape[:2]
        self.assertAlmostEqual(h / w, CARD_H / CARD_W, delta=0.1)
        # border pixels are bright
        self.assertGreater(out[5, 5], 150)

    def test_crop_photo_target(self):
        canvas, _ = _compose([(c, k, (100, 100)) for c, k in [_make_card(0.0)]],
                             (900, 900))
        crops = crop_polaroid_cards(canvas, target="photo")
        self.assertEqual(len(crops), 1)
        out = crops[0]["image"]
        self.assertLess(out.mean(), 120)  # photo area is dark in the fixture

    def test_crop_photo_skips_missing_photo_corners(self):
        canvas, _ = _compose([(c, k, (100, 100)) for c, k in [_make_card(0.0)]],
                             (900, 900))
        dets = detect_polaroid_cards(canvas)
        for d in dets:
            d.photo_corners = None
        self.assertEqual(crop_polaroid_cards(canvas, dets, target="photo"), [])
        self.assertEqual(len(crop_polaroid_cards(canvas, dets, target="card")), 1)

    def test_crop_rejects_bad_target(self):
        with self.assertRaises(ValueError):
            crop_polaroid_cards(np.zeros((10, 10), np.uint8), [], target="x")


def _quad_dims(quad):
    e = np.roll(quad, -1, axis=0) - quad
    lengths = np.linalg.norm(e, axis=1)
    a_ = (lengths[0] + lengths[2]) / 2.0
    b_ = (lengths[1] + lengths[3]) / 2.0
    return min(a_, b_), max(a_, b_)


def _photo_in_card_frame(det, fw=270, fh=430):
    m = cv2.getPerspectiveTransform(
        _order_corners(det.corners).astype(np.float32),
        np.array([[0, 0], [fw - 1, 0], [fw - 1, fh - 1], [0, fh - 1]],
                 np.float32))
    pts = cv2.perspectiveTransform(
        det.photo_corners.reshape(1, 4, 2).astype(np.float32), m).reshape(4, 2)
    return _order_corners(pts)


class TestPhotoConstraints(unittest.TestCase):
    def _scan_one(self, angle):
        canvas, _ = _compose([(c, k, (100, 100))
                              for c, k in [_make_card(angle)]], (900, 900))
        return canvas

    def test_photo_parallel_and_equal_side_margins(self):
        img = self._scan_one(6.0)
        (det,) = detect_polaroid_cards(img)
        self.assertIsNotNone(det.photo_corners)
        pts = _photo_in_card_frame(det)
        left = pts[0, 0]
        right = 269 - pts[1, 0]
        # equal side margins (photo centered on the card)
        self.assertAlmostEqual(left, right, delta=1.5)
        # parallel to the card edges: top edge horizontal, sides vertical
        self.assertAlmostEqual(pts[0, 1], pts[1, 1], delta=1.0)
        self.assertAlmostEqual(pts[3, 1], pts[2, 1], delta=1.0)
        self.assertAlmostEqual(pts[0, 0], pts[3, 0], delta=1.0)
        self.assertAlmostEqual(pts[1, 0], pts[2, 0], delta=1.0)

    def test_photo_aspect_matches_model_prior(self):
        img = self._scan_one(-4.0)
        (det,) = detect_polaroid_cards(img)
        self.assertIsNotNone(det.photo_corners)
        pts = _photo_in_card_frame(det)
        w = (pts[1, 0] - pts[0, 0] + pts[2, 0] - pts[3, 0]) / 2.0
        h = (pts[3, 1] - pts[0, 1] + pts[2, 1] - pts[1, 1]) / 2.0
        self.assertAlmostEqual(h / w, 62.0 / 46.0, delta=0.03)

    def test_photo_parallel_to_tilted_card(self):
        # heavily tilted card: photo must share the card's refined angle
        img = self._scan_one(17.0)
        (det,) = detect_polaroid_cards(img)
        self.assertIsNotNone(det.photo_corners)
        card_ang = det.angle_deg
        photo_edges = np.roll(det.photo_corners, -1, axis=0) - det.photo_corners
        lengths = np.linalg.norm(photo_edges, axis=1)
        idx = 1 if (lengths[1] + lengths[3]) >= (lengths[0] + lengths[2]) else 0
        v = photo_edges[idx]
        ang = float(np.degrees(np.arctan2(v[1], v[0])))
        ang = ((ang + 45.0) % 90.0) - 45.0
        self.assertAlmostEqual(ang, card_ang, delta=0.6)


class TestPhotoRegionFallbacks(unittest.TestCase):
    def _card(self):
        # Canonical square-ish outer card, matching the real mixed-format scan.
        card = np.full((430, 360), BORDER, dtype=np.uint8)
        quad = np.array(
            [[0, 0], [359, 0], [359, 429], [0, 429]], dtype=np.float64
        )
        return card, quad

    def _detect(self, card, quad):
        from negativecutter_core.polaroid import _detect_photo_region

        result = _detect_photo_region(
            card, quad, model=("square", 86.0 / 72.0, 1.0)
        )
        self.assertIsNotNone(result)
        return _order_corners(result)

    def test_incompatible_model_does_not_truncate_wide_photo(self):
        card, quad = self._card()
        # Measurements from the real wide photos: unequal side margins and a
        # tall photo that must not be shortened to the square model's 1:1 box.
        card[17:415, 67:329] = PHOTO
        pts = self._detect(card, quad)
        self.assertAlmostEqual(pts[0, 0], 67, delta=2.0)
        self.assertAlmostEqual(pts[1, 0], 328, delta=2.0)
        self.assertAlmostEqual(pts[0, 1], 17, delta=2.0)
        self.assertAlmostEqual(pts[2, 1], 414, delta=2.0)

    def test_bright_photo_top_recovers_from_measured_bottom_edge(self):
        card, quad = self._card()
        card[22:342, 20:341] = PHOTO
        # A bright sky can look identical to the white border in row profiles.
        # The model may recover the missed top, but must not extend below the
        # measured bottom into the white border.
        card[22:59, 20:341] = 250
        pts = self._detect(card, quad)
        self.assertLessEqual(pts[0, 1], 30.0)
        self.assertGreaterEqual(pts[2, 1], 336.0)
        self.assertLessEqual(pts[2, 1], 344.0)


class TestSizePrior(unittest.TestCase):
    def test_same_model_cards_converge_to_common_size(self):
        c1 = _make_card(2.0)
        c2 = _make_card(-3.0, size_scale=1.06)
        img, _ = _compose([(c1[0], c1[1], (40, 40)),
                           (c2[0], c2[1], (40, 850))], (900, 1650))
        dets = detect_polaroid_cards(img)
        self.assertEqual(len(dets), 2)
        dims = [_quad_dims(d.corners) for d in dets]
        # both cards are snapped to the same (median) size
        self.assertAlmostEqual(dims[0][0], dims[1][0], delta=2.0)
        self.assertAlmostEqual(dims[0][1], dims[1][1], delta=2.0)
        # and the common size is plausible (median of 1.0x and 1.06x)
        self.assertAlmostEqual(dims[0][1] / CARD_H, 1.03, delta=0.02)

    def test_single_card_keeps_measured_size(self):
        img, _ = _compose([(c, k, (100, 100))
                           for c, k in [_make_card(0.0, size_scale=1.06)]],
                          (1000, 1000))
        (det,) = detect_polaroid_cards(img)
        short, long_ = _quad_dims(det.corners)
        self.assertAlmostEqual(long_ / (CARD_H * 1.06), 1.0, delta=0.03)


class TestMergedSplit(unittest.TestCase):
    def _two_singles(self):
        s1 = _make_card(2.0)
        s2 = _make_card(-4.0)
        return [(s1[0], s1[1], (60, 40)), (s2[0], s2[1], (60, 420))]

    def test_split_vertical_touching_pair(self):
        # two cards stacked edge-to-edge: one tall invalid-aspect blob
        cards = self._two_singles()
        p1 = _make_card(0.0)
        p2 = _make_card(0.0)
        cards.append((p1[0], p1[1], (900, 60)))
        cards.append((p2[0], p2[1], (900 + CARD_H, 60)))
        img, _ = _compose(cards, (2100, 1250))
        dets = detect_polaroid_cards(img)
        self.assertEqual(len(dets), 4)
        for d in dets:
            short, long_ = _quad_dims(d.corners)
            self.assertAlmostEqual(short / CARD_W, 1.0, delta=0.08)
            self.assertAlmostEqual(long_ / CARD_H, 1.0, delta=0.08)

    def test_split_horizontal_pair_oversize(self):
        # side-by-side touching pair passes the aspect filter as one
        # oversized "square-ish" card and must be split by the size prior
        cards = self._two_singles()
        p1 = _make_card(0.0)
        p2 = _make_card(0.0)
        cards.append((p1[0], p1[1], (900, 60)))
        cards.append((p2[0], p2[1], (900, 60 + CARD_W)))
        img, _ = _compose(cards, (1700, 1300))
        dets = detect_polaroid_cards(img)
        self.assertEqual(len(dets), 4)
        for d in dets:
            short, long_ = _quad_dims(d.corners)
            self.assertAlmostEqual(short / CARD_W, 1.0, delta=0.08)
            self.assertAlmostEqual(long_ / CARD_H, 1.0, delta=0.08)


class BottomBorderOrientationTest(unittest.TestCase):
    def test_rotation_puts_thickest_border_down(self):
        cases = [
            ([[50, 20], [350, 20], [350, 220], [50, 220]], 0),   # bottom
            ([[50, 80], [350, 80], [350, 280], [50, 280]], 2),   # top
            ([[100, 20], [390, 20], [390, 280], [100, 280]], 1), # left
            ([[10, 20], [300, 20], [300, 280], [10, 280]], 3),   # right
        ]
        for box, expected in cases:
            self.assertEqual(
                bottom_border_rotation(np.array(box, float), 300, 400),
                expected, box)

    def test_uniform_border_is_not_rotated(self):
        box = [[20, 20], [380, 20], [380, 280], [20, 280]]
        self.assertEqual(bottom_border_rotation(np.array(box, float), 300, 400), 0)


class PhotoBoxFallbackTest(unittest.TestCase):
    def test_missing_photo_box_is_inferred_from_siblings(self):
        def make(x, with_photo):
            corners = np.array([[x, 0], [x + 100, 0],
                                [x + 100, 200], [x, 200]], float)
            photo = None
            if with_photo:
                photo = np.array([[x + 10, 5], [x + 90, 5],
                                  [x + 90, 160], [x + 10, 160]], float)
            return PolaroidCard(corners=corners, photo_corners=photo,
                                angle_deg=0.0, area=20000.0, confidence=1.0)

        cards = [make(0, True), make(200, True), make(400, False)]
        _fill_missing_photo_boxes(cards)

        self.assertIsNotNone(cards[2].photo_corners)
        np.testing.assert_allclose(
            cards[2].photo_corners,
            [[410, 5], [490, 5], [490, 160], [410, 160]], atol=1.0)


class BorderRotationTest(unittest.TestCase):
    def test_measured_border_beats_a_fooled_photo_box(self):
        card = np.full((1000, 800, 3), 30, np.uint8)
        card[:300] = 240
        card[900:] = 240
        photo_box = np.array([[50, 300], [750, 300],
                              [750, 900], [50, 900]], float)

        self.assertEqual(best_border_rotation(card, photo_box, 1000, 800), 2)

    def test_gradient_wide_border_beats_clean_narrow_side(self):
        # The wide bottom border carries a gentle lighting gradient and a few
        # dark specks along the card edge, while the right border is cleaner
        # but narrower.  The measured bottom must still win.
        card = np.full((1000, 800), 120, np.uint8)
        card[:40] = 245
        card[:, :40] = 245
        card[:, 680:] = 245
        card[820:] = np.linspace(238, 250, 800).astype(np.uint8)
        card[820:, :4] = 45
        photo_box = np.array([[40, 40], [680, 40],
                              [680, 820], [40, 820]], float)

        self.assertEqual(best_border_rotation(card, photo_box, 1000, 800), 0)

    def test_dark_edge_band_keeps_narrow_top_border_narrow(self):
        # Upright card with the wide border at the bottom, but the crop ends
        # in a dark scanner-bed band.  The measurable top border is the real
        # narrow one and matches its photo-box margin, so it must not flip
        # the card upside down.
        card = np.full((1000, 800), 120, np.uint8)
        card[:72] = 245
        card[:, :40] = 245
        card[:, 760:] = 245
        card[820:] = 245
        card[994:] = 25
        photo_box = np.array([[40, 72], [759, 72],
                              [759, 819], [40, 819]], float)

        self.assertEqual(best_border_rotation(card, photo_box, 1000, 800), 0)

    def test_near_white_photo_band_is_not_a_border(self):
        # A near-white photo band with a few dark details is much brighter
        # than photo content but still below the card's white level; it must
        # not be measured as a wide border and flip the card.
        card = np.full((1000, 800), 120, np.uint8)
        card[:40] = 245
        card[:, :40] = 245
        card[:, 760:] = 245
        card[820:] = 245
        card[40:500] = 238
        card[40:500, 200] = 0
        card[40:500, 400] = 0
        card[40:500, 600] = 0
        photo_box = np.array([[40, 40], [759, 40],
                              [759, 819], [40, 819]], float)

        self.assertEqual(best_border_rotation(card, photo_box, 1000, 800), 0)

    def test_bright_photo_leak_does_not_override_photo_box(self):
        # Bright sky at the top of the photo is as luminous as the border,
        # so the measured top run leaks into it.  The photo box's bottom
        # margin is corroborated by the measurement, so the card stays
        # upright instead of flipping 180 degrees.
        card = np.full((1000, 800), 120, np.uint8)
        card[:40] = 245
        card[:, :40] = 245
        card[:, 760:] = 245
        card[820:] = 245
        card[40:340] = 245
        photo_box = np.array([[40, 40], [759, 40],
                              [759, 819], [40, 819]], float)

        self.assertEqual(best_border_rotation(card, photo_box, 1000, 800), 0)

    def test_measured_wide_border_overrides_a_fooled_photo_box(self):
        # The photo box thinks the top margin is wide, but the measured
        # border shows a wide bottom border that the photo box missed on
        # that side (bright content swallowed it): the measurement wins.
        card = np.full((1000, 800), 120, np.uint8)
        card[:40] = 245
        card[:, :40] = 245
        card[:, 760:] = 245
        card[820:] = 245
        photo_box = np.array([[40, 200], [759, 200],
                              [759, 939], [40, 939]], float)

        self.assertEqual(best_border_rotation(card, photo_box, 1000, 800), 0)

    def test_unmeasurable_border_falls_back_to_photo_box(self):
        card = np.full((1000, 800, 3), 120, np.uint8)
        photo_box = np.array([[50, 50], [750, 50],
                              [750, 900], [50, 900]], float)

        self.assertEqual(best_border_rotation(card, photo_box, 1000, 800), 0)


if __name__ == "__main__":
    unittest.main()
