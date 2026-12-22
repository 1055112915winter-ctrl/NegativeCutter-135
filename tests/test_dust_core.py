import sys
import unittest
from pathlib import Path

import cv2
import numpy as np


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from negativecutter_core import dust, hairs


def _gradient(h=400, w=600, value=120):
    """Smooth BGR background: slow gradients must not trigger detection."""
    y = np.linspace(0, 30, h, dtype=np.float32)[:, None]
    x = np.linspace(0, 20, w, dtype=np.float32)[None, :]
    base = value + y + x
    return np.dstack([base, base - 10, base + 10]).clip(0, 255).astype(np.uint8)


def _plant(img, x, y, r, value):
    cv2.circle(img, (x, y), r, value, -1)
    return img


class SensitivityTest(unittest.TestCase):
    def test_threshold_decreases_as_sensitivity_rises(self):
        t15 = dust.sensitivity_to_threshold(15)
        t30 = dust.sensitivity_to_threshold(30)
        t45 = dust.sensitivity_to_threshold(45)
        self.assertGreater(t15, t30)
        self.assertGreater(t30, t45)

    def test_threshold_is_clamped_to_valid_range(self):
        self.assertEqual(dust.sensitivity_to_threshold(1),
                         dust.sensitivity_to_threshold(0))
        self.assertEqual(dust.sensitivity_to_threshold(100),
                         dust.sensitivity_to_threshold(200))
        self.assertGreaterEqual(dust.sensitivity_to_threshold(100), 4.0)


class DetectionTest(unittest.TestCase):
    def test_ambiguous_highlights_and_missing_donor_are_preserved(self):
        img = np.full((220, 320, 3), 12, np.uint8)
        cv2.ellipse(img, (100, 100), (7, 5), 25, 0, 360, (39, 46, 65), -1)
        self.assertFalse(dust.detect_spots(img, max_bbox=96).mask.any())
        # A large repair has no intact neighbouring patch in this crop.
        patch = np.full((40, 40, 3), 100, np.uint8)
        patch[8:32, 8:32] = 30
        mask = (patch[:, :, 0] == 30).astype(np.uint8)
        np.testing.assert_array_equal(dust.repair_region(patch, mask), patch)

    def test_grain_preserved_around_and_inside_repair(self):
        rng = np.random.default_rng(123)
        grain = cv2.GaussianBlur(rng.normal(size=(320, 480)).astype(np.float32), (0, 0), 1)
        sky = (68 + 4 * grain / grain.std()).astype(np.uint8)
        img = cv2.cvtColor(sky, cv2.COLOR_GRAY2BGR)
        cv2.circle(img, (240, 160), 18, (93,) * 3, -1)
        cv2.circle(img, (240, 160), 15, (43,) * 3, -1)
        mask = dust.detect_spots(img, max_bbox=96).mask
        y, x = np.ogrid[:320, :480]
        distance = np.hypot(x - 240, y - 160)
        self.assertTrue(mask[distance <= 18].all())
        self.assertLess(mask[distance > 23].sum(), 10)
        fixed = dust.repair_image(img.copy(), mask)
        self.assertGreater(fixed[distance < 14, 0].std(), 3.4)
        np.testing.assert_array_equal(fixed[mask == 0], img[mask == 0])

    def test_rimmed_dust_on_grain(self):
        rng = np.random.default_rng(51)
        sky = rng.normal(60, 6, (400, 600, 3)).astype(np.uint8)
        img = sky.copy()
        for width, level in [(21, 87), (15, 40)]:
            cv2.line(img, (80, 75), (135, 120), (level,) * 3, width)
            cv2.circle(img, (300, 100), width, (level,) * 3, -1)
        result = dust.detect_spots(img, max_bbox=96)
        self.assertLess(result.mask[200:].mean(), 0.001)
        self.assertTrue(result.mask[100, 300] and result.mask[96, 105])
        fixed = dust.repair_image(img.copy(), result.mask)
        np.testing.assert_array_equal(fixed[result.mask == 0], img[result.mask == 0])
        core = fixed[91:110, 291:310]
        self.assertLess(abs(core.mean() - 60), 3)
        self.assertGreater(core.std(), 4)

    def test_bright_dark_and_color_spots_are_detected(self):
        img = _gradient()
        _plant(img, 100, 100, 3, (255, 255, 255))   # bright
        _plant(img, 300, 150, 3, (0, 0, 0))         # dark
        _plant(img, 500, 300, 3, (60, 60, 255))     # color cast
        result = dust.detect_spots(img, sensitivity=30)
        hits = [(s.x, s.y) for s in result.spots]
        for (x, y) in ((100, 100), (300, 150), (500, 300)):
            self.assertTrue(
                any(abs(hx - x) <= 4 and abs(hy - y) <= 4 for hx, hy in hits),
                f"spot at {(x, y)} not detected: {hits}",
            )

    def test_smooth_background_yields_no_spots(self):
        result = dust.detect_spots(_gradient(), sensitivity=30)
        self.assertEqual(result.spots, [])
        self.assertEqual(int(result.mask.sum()), 0)

    def test_large_smooth_content_is_not_detected(self):
        img = _gradient()
        blob = np.zeros(img.shape[:2], np.uint8)
        cv2.circle(blob, (200, 200), 60, 255, -1)
        blob = cv2.GaussianBlur(blob, (61, 61), 0)
        img = cv2.add(img, cv2.cvtColor(blob // 2, cv2.COLOR_GRAY2BGR))
        result = dust.detect_spots(img, sensitivity=30, max_bbox=40)
        self.assertEqual(result.spots, [])

    def test_hard_blob_is_not_flagged_as_one_spot(self):
        # A hard-edged white disk is rejected as a whole; only rim slivers
        # (thin top-hat artifacts) may survive, never the blob body.
        img = _gradient()
        _plant(img, 200, 200, 30, (255, 255, 255))
        result = dust.detect_spots(img, sensitivity=30, max_bbox=40)
        for spot in result.spots:
            self.assertLessEqual(max(spot.width, spot.height), 40)
        self.assertFalse(result.mask[200, 200])

    def test_long_scratch_is_rejected_by_bbox(self):
        img = _gradient()
        cv2.line(img, (50, 200), (500, 210), (255, 255, 255), 2)
        result = dust.detect_spots(img, sensitivity=30, max_bbox=40)
        self.assertEqual(result.spots, [])

    def test_min_area_rejects_single_pixel_noise(self):
        img = _gradient()
        img[100, 100] = (255, 255, 255)
        strict = dust.detect_spots(img, sensitivity=30, min_area=3)
        self.assertEqual(strict.spots, [])
        loose = dust.detect_spots(img, sensitivity=30, min_area=1)
        self.assertTrue(loose.spots)

    def test_spot_on_tile_seam_is_counted_once(self):
        img = _gradient(h=2500, w=2500)
        _plant(img, 150, dust.TILE_SIZE, 4, (255, 255, 255))  # on y=2048 seam
        _plant(img, dust.TILE_SIZE, 2000, 4, (0, 0, 0))       # on x=2048 seam
        result = dust.detect_spots(img, sensitivity=30)
        self.assertEqual(len(result.spots), 2)

    def test_progress_and_cancellation(self):
        calls = []
        dust.detect_spots(_gradient(), on_progress=calls.append)
        self.assertTrue(calls)
        self.assertAlmostEqual(calls[-1], 1.0)

        with self.assertRaises(dust.DustCancelledError):
            dust.detect_spots(_gradient(), is_cancelled=lambda: True)

    def test_result_reports_image_geometry(self):
        result = dust.detect_spots(_gradient(h=123, w=456), sensitivity=30)
        self.assertEqual((result.image_width, result.image_height), (456, 123))
        self.assertEqual(result.mask.shape, (123, 456))
        self.assertEqual(result.mask.dtype, np.uint8)
        self.assertLessEqual(result.mask.max(), 1)


class ExclusionTest(unittest.TestCase):
    def test_active_mask_drops_only_excluded_spots(self):
        img = _gradient()
        _plant(img, 100, 100, 3, (255, 255, 255))
        _plant(img, 400, 300, 3, (0, 0, 0))
        result = dust.detect_spots(img, sensitivity=30)
        self.assertEqual(len(result.spots), 2)

        kept = result.active_mask(excluded=[0])
        self.assertLess(int(kept.sum()), int(result.mask.sum()))
        # The other spot's centroid must survive the exclusion.
        other = result.spots[1]
        self.assertTrue(kept[other.y, other.x] or kept[other.y - 2:other.y + 3,
                                                         other.x - 2:other.x + 3].any())
        self.assertEqual(int(result.active_mask(excluded=[0, 1]).sum()), 0)

    def test_exclude_with_out_of_range_index_raises(self):
        img = _gradient()
        _plant(img, 100, 100, 3, (255, 255, 255))
        result = dust.detect_spots(img, sensitivity=30)
        with self.assertRaises(IndexError):
            result.active_mask(excluded=[5])


class RepairTest(unittest.TestCase):
    def _repaired_value(self, img, mask, x, y):
        out = dust.repair_region(img, mask)
        return out[y, x]

    def test_8bit_bgr_spot_is_filled_from_surroundings(self):
        img = _gradient()
        _plant(img, 300, 200, 3, (255, 255, 255))
        result = dust.detect_spots(img, sensitivity=30)
        out = dust.repair_region(img, result.mask)
        self.assertEqual(out.dtype, np.uint8)
        self.assertEqual(out.shape, img.shape)
        self.assertLess(abs(int(out[200, 300, 0]) - int(img[200, 304, 0])), 30)

    def test_16bit_repair_preserves_depth_and_fills_spot(self):
        img8 = _gradient()
        _plant(img8, 300, 200, 3, (255, 255, 255))
        img16 = img8.astype(np.uint16) * 257
        mask = np.zeros(img16.shape[:2], np.uint8)
        cv2.circle(mask, (300, 200), 5, 1, -1)
        out = dust.repair_region(img16, mask)
        self.assertEqual(out.dtype, np.uint16)
        self.assertLess(abs(int(out[200, 300, 0]) - int(out[200, 304, 0])), 3000)
        # Untouched pixels must be bit-identical.
        self.assertTrue(np.array_equal(out[0:100], img16[0:100]))

    def test_gray_image_stays_2d(self):
        img = _gradient()[:, :, 0].copy()
        _plant(img, 200, 150, 3, 255)
        mask = np.zeros(img.shape, np.uint8)
        cv2.circle(mask, (200, 150), 5, 1, -1)
        out = dust.repair_region(img, mask)
        self.assertEqual(out.ndim, 2)
        self.assertEqual(out.dtype, np.uint8)
        self.assertLess(int(out[150, 200]), 200)

    def test_bgra_alpha_channel_survives(self):
        img = cv2.cvtColor(_gradient(), cv2.COLOR_BGR2BGRA)
        img[:, :, 3] = 200
        _plant(img, 200, 150, 3, (255, 255, 255, 200))
        mask = np.zeros(img.shape[:2], np.uint8)
        cv2.circle(mask, (200, 150), 5, 1, -1)
        out = dust.repair_region(img, mask)
        self.assertEqual(out.shape[2], 4)
        self.assertTrue((out[:, :, 3] == 200).all())

    def test_bgra16_repair_preserves_depth_and_alpha(self):
        img = cv2.cvtColor(_gradient(), cv2.COLOR_BGR2BGRA).astype(np.uint16) * 257
        img[:, :, 3] = 40000
        mask = np.zeros(img.shape[:2], np.uint8)
        cv2.circle(mask, (200, 150), 5, 1, -1)
        out = dust.repair_region(img, mask)
        self.assertEqual(out.dtype, np.uint16)
        self.assertTrue((out[:, :, 3] == 40000).all())

    def test_repair_image_tiled_matches_direct_repair(self):
        img = _gradient(h=800, w=900)
        _plant(img, 150, 256, 3, (255, 255, 255))  # on the tile=256 y-seam
        _plant(img, 700, 700, 3, (0, 0, 0))
        mask = np.zeros(img.shape[:2], np.uint8)
        cv2.circle(mask, (150, 256), 5, 1, -1)
        cv2.circle(mask, (700, 700), 5, 1, -1)
        out = dust.repair_image(img, mask, tile=256)
        self.assertLess(int(out[256, 150, 0]), 200)
        self.assertGreater(int(out[700, 700, 0]), 50)

    def test_repair_image_cancellation(self):
        img = _gradient()
        mask = np.zeros(img.shape[:2], np.uint8)
        with self.assertRaises(dust.DustCancelledError):
            dust.repair_image(img, mask, is_cancelled=lambda: True)


class IoTest(unittest.TestCase):
    def test_write_and_read_roundtrip(self):
        import tempfile
        from pathlib import Path

        img = _gradient()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "roundtrip.png"
            dust.write_image(path, img)
            back = dust.imread_any(path)
        self.assertEqual(back.shape, img.shape)
        self.assertTrue(np.array_equal(back, img))

    def test_imread_missing_file_raises(self):
        with self.assertRaises((FileNotFoundError, ValueError)):
            dust.imread_any("/nonexistent/definitely-missing.tif")


class AdaptiveDustTest(unittest.TestCase):
    def test_filter_textured_rejects_components_on_texture(self):
        gray = np.full((200, 200), 120, np.uint8)
        cv2.circle(gray, (50, 50), 3, 255, -1)
        yy, xx = np.mgrid[0:200, 0:200]
        weave = (120 + 25 * np.sin(xx / 1.3) * np.sin(yy / 1.3)).clip(0, 255)
        gray[100:200, 100:200] = weave[100:200, 100:200].astype(np.uint8)
        cv2.circle(gray, (150, 150), 3, 255, -1)
        mask = np.zeros_like(gray)
        mask[47:54, 47:54] = 1
        mask[147:154, 147:154] = 1

        filtered = dust.filter_textured(mask, gray, 6.0)

        self.assertEqual(int(filtered[50, 50]), 1)
        self.assertEqual(int(filtered[150, 150]), 0)

    def test_dark_flat_boost_finds_faint_dust(self):
        img = np.zeros((400, 600, 3), np.uint8)
        img[:, :, 0] = 26
        img[:, :, 1] = 30
        img[:, :, 2] = 34
        cv2.circle(img, (100, 100), 3, (40, 44, 48), -1)

        found = dust.detect_spots(img, sensitivity=30)
        hits = [(s.x, s.y) for s in found.spots]
        self.assertTrue(any(abs(x - 100) <= 4 and abs(y - 100) <= 4
                            for x, y in hits), hits)

        plain = dust.detect_spots(img, sensitivity=30, dark_boost=False)
        self.assertFalse(any(abs(s.x - 100) <= 4 and abs(s.y - 100) <= 4
                             for s in plain.spots))

    def test_dark_boost_leaves_bright_background_alone(self):
        img = _gradient(h=400, w=600, value=150)
        cv2.circle(img, (100, 100), 3, (162, 152, 172), -1)
        found = dust.detect_spots(img, sensitivity=30)
        self.assertFalse(any(abs(s.x - 100) <= 4 and abs(s.y - 100) <= 4
                             for s in found.spots),
                         [(s.x, s.y) for s in found.spots])


class HairTest(unittest.TestCase):
    def test_soft_hair_on_dark_background_is_removed(self):
        img = np.full((600, 600, 3), 40, np.uint8)
        pts = np.array([[100, 120], [140, 200], [200, 240], [230, 330]], np.int32)
        cv2.polylines(img, [pts], False, (200, 200, 200), 3, cv2.LINE_AA)
        img = cv2.GaussianBlur(img, (9, 9), 0)

        result = hairs.detect_hairs(img)
        self.assertGreater(int(result.mask.sum()), 0)
        out = hairs.repair_hairs(img.copy(), result)

        clean = cv2.GaussianBlur(
            np.full_like(img, 40), (9, 9), 0)
        mask = result.mask.astype(bool)
        delta = np.abs(out[mask].astype(int) - clean[mask].astype(int))
        self.assertLess(float(delta.mean()), 12)

    def test_bright_blob_is_not_a_hair(self):
        img = np.full((600, 600, 3), 40, np.uint8)
        cv2.circle(img, (300, 300), 70, (200, 200, 200), -1)
        img = cv2.GaussianBlur(img, (9, 9), 0)

        result = hairs.detect_hairs(img)
        self.assertEqual(int(result.mask[300, 300]), 0)


if __name__ == "__main__":
    unittest.main()
