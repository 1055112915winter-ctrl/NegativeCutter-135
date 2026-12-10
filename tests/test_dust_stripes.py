import sys
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from negativecutter_core import dust, lama_component, tilted_stripes


def _gradient(h=1200, w=800, value=120):
    """Smooth BGR background: slow gradients must not trigger detection."""
    y = np.linspace(0, 30, h, dtype=np.float32)[:, None]
    x = np.linspace(0, 20, w, dtype=np.float32)[None, :]
    base = value + y + x
    return np.dstack([base, base - 10, base + 10]).clip(0, 255).astype(np.uint8)


def _vstripe(img, x, width=2, y0=0, y1=None, delta=45, channel=None):
    """Add a constant vertical stripe; negative delta makes a dark stripe."""
    y1 = img.shape[0] if y1 is None else y1
    region = img[y0:y1, x:x + width]
    if channel is not None:
        region[:, :, channel] = np.clip(
            region[:, :, channel].astype(int) + delta, 0, 255)
    else:
        img[y0:y1, x:x + width] = np.clip(region.astype(int) + delta, 0, 255)
    return img


class StripeDetectionTest(unittest.TestCase):
    def test_bright_full_height_stripe_is_detected(self):
        img = _vstripe(_gradient(), 400, delta=45)
        result = dust.detect_stripes(img, sensitivity=30)
        self.assertTrue(result.bands)
        self.assertTrue(any(abs(b.x - 400) <= 3 for b in result.bands))
        self.assertGreater(int(result.mask[:, 400].sum()), int(1200 * 0.8))

    def test_dark_stripe_is_detected(self):
        img = _vstripe(_gradient(), 300, delta=-45)
        result = dust.detect_stripes(img, sensitivity=30)
        self.assertTrue(any(abs(b.x - 300) <= 3 for b in result.bands))

    def test_single_channel_color_stripe_is_detected(self):
        img = _vstripe(_gradient(), 500, delta=60, channel=2)  # red only
        result = dust.detect_stripes(img, sensitivity=30)
        self.assertTrue(any(abs(b.x - 500) <= 3 for b in result.bands))

    def test_faint_stripe_is_detected(self):
        # ~3 gray levels: clearly visible to the eye, below any pixel threshold
        img = _vstripe(_gradient(), 400, delta=3)
        result = dust.detect_stripes(img, sensitivity=30)
        self.assertTrue(any(abs(b.x - 400) <= 3 for b in result.bands))

    def test_faint_single_channel_stripe_is_detected(self):
        img = _vstripe(_gradient(), 500, delta=6, channel=1)
        result = dust.detect_stripes(img, sensitivity=30)
        self.assertTrue(any(abs(b.x - 500) <= 3 for b in result.bands))

    def test_soft_ramp_is_not_a_stripe(self):
        # Photo-edge style soft transition: 25 levels spread over 30 columns
        img = _gradient()
        ramp = np.linspace(0, 25, 30)[None, :, None]
        img[:, 400:430] = np.clip(img[:, 400:430].astype(float) + ramp, 0, 255).astype(np.uint8)
        img[:, 430:] = np.clip(img[:, 430:].astype(int) + 25, 0, 255)
        result = dust.detect_stripes(img, sensitivity=30)
        self.assertEqual(result.bands, [])

    def test_partial_stripe_covering_most_rows_is_detected(self):
        img = _vstripe(_gradient(), 400, y1=720)  # 60% of 1200 rows
        result = dust.detect_stripes(img, sensitivity=30)
        self.assertTrue(any(abs(b.x - 400) <= 3 for b in result.bands))

    def test_short_vertical_content_is_rejected(self):
        img = _vstripe(_gradient(), 400, y1=200)  # below min_run and min_fraction
        result = dust.detect_stripes(img, sensitivity=30)
        self.assertEqual(result.bands, [])
        self.assertEqual(int(result.mask.sum()), 0)

    def test_step_edge_is_not_a_stripe(self):
        img = _gradient()
        img[:, 400:] = np.clip(img[:, 400:].astype(int) + 40, 0, 255)
        result = dust.detect_stripes(img, sensitivity=30)
        self.assertEqual(result.bands, [])

    def test_smooth_background_has_no_stripes(self):
        result = dust.detect_stripes(_gradient(), sensitivity=30)
        self.assertEqual(result.bands, [])
        self.assertEqual(int(result.mask.sum()), 0)

    def test_grain_noise_has_no_stripes(self):
        rng = np.random.default_rng(7)
        base = _gradient().astype(np.int16)
        img = (base + rng.normal(0, 6, base.shape)).clip(0, 255).astype(np.uint8)
        result = dust.detect_stripes(img, sensitivity=30)
        self.assertEqual(result.bands, [])

    def test_spot_channel_still_rejects_stripes(self):
        # The two channels are disjoint: detect_spots must keep ignoring the
        # stripe (max_bbox), detect_stripes owns it.
        img = _vstripe(_gradient(), 400, delta=45)
        result = dust.detect_spots(img, sensitivity=30)
        self.assertEqual(int(result.mask[:, 400].sum()), 0)

    def test_result_reports_image_geometry(self):
        result = dust.detect_stripes(_gradient(h=900, w=700), sensitivity=30)
        self.assertEqual((result.image_width, result.image_height), (700, 900))
        self.assertEqual(result.mask.shape, (900, 700))
        self.assertEqual(result.mask.dtype, np.uint8)
        self.assertLessEqual(result.mask.max(), 1)

    def test_progress_and_cancellation(self):
        calls = []
        dust.detect_stripes(_gradient(), on_progress=calls.append)
        self.assertTrue(calls)
        self.assertAlmostEqual(calls[-1], 1.0)

        with self.assertRaises(dust.DustCancelledError):
            dust.detect_stripes(_gradient(), is_cancelled=lambda: True)


class StripeRepairTest(unittest.TestCase):
    def test_8bit_bgr_stripe_is_filled_from_flanks(self):
        clean = _gradient()
        img = _vstripe(clean.copy(), 400, delta=45)
        result = dust.detect_stripes(img, sensitivity=30)
        out = dust.repair_stripes(img, result.mask)
        self.assertIs(out, img)  # in place
        self.assertEqual(out.dtype, np.uint8)
        for x in (400, 401):
            self.assertTrue(
                (np.abs(out[:, x].astype(int) - clean[:, x].astype(int)) <= 2).all(),
                f"column {x} not restored",
            )

    def test_gray_image_stays_2d(self):
        img = _gradient()[:, :, 0].copy()
        _vstripe(img, 200, delta=45)
        result = dust.detect_stripes(img, sensitivity=30)
        out = dust.repair_stripes(img, result.mask)
        self.assertEqual(out.ndim, 2)
        self.assertLess(abs(int(out[600, 200]) - int(out[600, 196])), 10)

    def test_bgra_alpha_channel_survives(self):
        img = cv2.cvtColor(_gradient(), cv2.COLOR_BGR2BGRA)
        img[:, :, 3] = 200
        img[:, 400:402, :3] = np.clip(img[:, 400:402, :3].astype(int) + 45, 0, 255)
        result = dust.detect_stripes(img, sensitivity=30)
        out = dust.repair_stripes(img, result.mask)
        self.assertEqual(out.shape[2], 4)
        self.assertTrue((out[:, :, 3] == 200).all())
        self.assertLess(abs(int(out[600, 400, 0]) - int(out[600, 396, 0])), 10)

    def test_16bit_end_to_end_preserves_depth(self):
        clean16 = (_gradient().astype(np.uint16)) * 257
        img16 = _vstripe(clean16.copy(), 400, delta=45 * 257)
        result = dust.detect_stripes(img16, sensitivity=30)
        self.assertTrue(result.bands)
        out = dust.repair_stripes(img16, result.mask)
        self.assertEqual(out.dtype, np.uint16)
        self.assertLess(abs(int(out[600, 400, 0]) - int(out[600, 396, 0])), 2000)
        # Untouched pixels must be bit-identical.
        self.assertTrue(np.array_equal(out[:, 100:300], clean16[:, 100:300]))

    def test_repair_progress_and_cancellation(self):
        img = _vstripe(_gradient(), 400, delta=45)
        result = dust.detect_stripes(img, sensitivity=30)
        calls = []
        dust.repair_stripes(img.copy(), result.mask, on_progress=calls.append)
        self.assertTrue(calls)
        self.assertAlmostEqual(calls[-1], 1.0)

        with self.assertRaises(dust.DustCancelledError):
            dust.repair_stripes(img.copy(), result.mask,
                                is_cancelled=lambda: True)

    def test_repair_expands_to_wide_stripe_shoulders(self):
        clean = _gradient()
        img = clean.copy()
        img[:, 390:412, 1] = np.clip(
            img[:, 390:412, 1].astype(int) + 35, 0, 255)
        mask = np.zeros(img.shape[:2], np.uint8)
        mask[:, 396:402] = 1  # detector found only the stripe's core

        out = dust.repair_stripes(img, mask)

        self.assertTrue(
            (np.abs(out[:, 390:412].astype(int)
                    - clean[:, 390:412].astype(int)) <= 2).all())
        self.assertTrue(np.array_equal(out[:, 300:370], clean[:, 300:370]))

    def test_repair_follows_drifting_bright_and_dark_stripes(self):
        for delta in (40, -40):
            with self.subTest(delta=delta):
                clean = _gradient()
                img = clean.copy()
                changed = np.zeros(img.shape[:2], bool)
                for y in range(img.shape[0]):
                    x = 400 + int(round(8 * np.sin(y / 100.0)))
                    region = img[y, x:x + 4, 1].astype(int) + delta
                    img[y, x:x + 4, 1] = np.clip(region, 0, 255)
                    changed[y, x:x + 4] = True
                mask = np.zeros(img.shape[:2], np.uint8)
                mask[:, 400:404] = 1  # line is fully detached at both extremes

                out = dust.repair_stripes(img, mask)

                self.assertTrue(
                    (np.abs(out[changed].astype(int)
                            - clean[changed].astype(int)) <= 2).all())
                untouched = ~(changed | mask.astype(bool))
                self.assertTrue(np.array_equal(out[untouched], clean[untouched]))

    def test_repair_bridges_vertical_detection_gaps_with_row_evidence(self):
        clean = _gradient()
        img = _vstripe(clean.copy(), 400, width=4, delta=35, channel=1)
        mask = np.zeros(img.shape[:2], np.uint8)
        mask[500:550, 400:404] = 1  # one short surviving detection fragment

        out = dust.repair_stripes(img, mask)

        self.assertTrue(
            (np.abs(out[:, 400:404].astype(int)
                    - clean[:, 400:404].astype(int)) <= 2).all())

    def test_vertical_search_margin_does_not_change_clean_rows(self):
        clean = _gradient()
        img = clean.copy()
        mask = np.zeros(img.shape[:2], np.uint8)
        mask[500:550, 400:404] = 1

        out = dust.repair_stripes(img, mask)

        untouched = ~mask.astype(bool)
        self.assertTrue(np.array_equal(out[untouched], clean[untouched]))

    def test_empty_mask_is_a_no_op(self):
        img = _gradient()
        before = img.copy()
        mask = np.zeros(img.shape[:2], np.uint8)
        dust.repair_stripes(img, mask)
        self.assertTrue(np.array_equal(img, before))


def _tilted(img, slope, intercept, channel, delta, width=3, y0=0, y1=None):
    """Add a tilted constant-colour line; channel is a BGR index."""
    y1 = img.shape[0] if y1 is None else y1
    half = width // 2
    for y in range(y0, y1):
        x = int(round(slope * y + intercept))
        x0, x1 = max(0, x - half), min(img.shape[1], x + half + 1)
        if channel is not None:
            region = img[y, x0:x1, channel].astype(int) + delta
            img[y, x0:x1, channel] = np.clip(region, 0, 255)
        else:
            img[y, x0:x1] = np.clip(
                img[y, x0:x1].astype(int) + delta, 0, 255)
    return img


def _flatline(img, slope, intercept, channel, delta, width=2):
    """Add a near-horizontal constant-colour line: y = slope * x + intercept."""
    height, w = img.shape[:2]
    half = width // 2
    for x in range(w):
        y = int(round(slope * x + intercept))
        y0, y1 = max(0, y - half), min(height, y + half + 1)
        region = img[y0:y1, x, channel].astype(int) + delta
        img[y0:y1, x, channel] = np.clip(region, 0, 255)
    return img


def _soft_band(img, slope, intercept, channel, amplitude, sigma, y0, y1):
    """Add a smooth Gaussian band around x = slope * y + intercept."""
    ys = np.arange(y0, y1)
    xc = slope * ys + intercept
    d = np.arange(img.shape[1], dtype=np.float32)[:, None] - xc[None, :]
    profile = amplitude * np.exp(-0.5 * (d / sigma) ** 2)
    region = img[y0:y1].astype(np.float32)
    region[:, :, channel] += profile.T
    img[y0:y1] = np.clip(region, 0, 255).astype(np.uint8)
    return img


def _box_band(img, slope, intercept, channel, delta, half, y0, y1, edge=2.0):
    """Add a flat-topped band of ``2 * half`` px, with ``edge`` px shoulders."""
    ys = np.arange(y0, y1)
    xc = slope * ys + intercept
    d = np.abs(np.arange(img.shape[1], dtype=np.float32)[:, None] - xc[None, :])
    profile = np.clip((half + edge - d) / edge, 0.0, 1.0) * delta
    region = img[y0:y1].astype(np.float32)
    region[:, :, channel] += profile.T
    img[y0:y1] = np.clip(region, 0, 255).astype(np.uint8)
    return img


def _dark_grain(h=1600, w=2400, value=55, sigma=7.0, seed=11):
    """Dark, grainy photo background: busy for ``split_tracks``."""
    rng = np.random.default_rng(seed)
    y = np.linspace(0, 18, h, dtype=np.float32)[:, None]
    x = np.linspace(0, 12, w, dtype=np.float32)[None, :]
    base = value + y + x
    img = np.dstack([base, base - 6, base + 6])
    img = img + rng.normal(0, sigma, img.shape)
    return np.clip(img, 0, 255).astype(np.uint8)


def _line_residual(img, track, step=40, window=20, reach=400):
    """Median red excess of the line core over the row's local background.

    Both sides are windowed so grain does not pass for a residue: a repaired
    line sits at the background level, a surviving one stays tens of levels
    above it.
    """
    bgr8, _ = dust.to_bgr8(img)
    excess = (bgr8[:, :, 2].astype(np.float32)
              - 0.5 * (bgr8[:, :, 0].astype(np.float32)
                       + bgr8[:, :, 1].astype(np.float32)))
    half = max(2, int(track.width) // 2)
    residual = []
    for y in range(max(0, track.y0), min(img.shape[0], track.y1), step):
        xc = int(round(track.slope * y + track.intercept))
        if xc - reach < 0 or xc + reach >= img.shape[1]:
            continue
        y0, y1 = max(0, y - window), min(img.shape[0], y + window)
        core = float(excess[y0:y1, xc - half:xc + half + 1].mean())
        bg = float(np.median(np.concatenate((
            excess[y0:y1, xc - reach:xc - 120].ravel(),
            excess[y0:y1, xc + 120:xc + reach].ravel()))))
        residual.append(abs(core - bg))
    return float(np.median(residual)) if residual else float("inf")


class TiltedStripeTest(unittest.TestCase):
    def test_detects_tilted_green_and_red_lines(self):
        img = _gradient(1200, 1600)
        _tilted(img, 0.02, 300, 1, 16)     # green
        _tilted(img, -0.015, 1150, 2, 16)  # red

        tracks = tilted_stripes.detect_tilted_stripes(
            img, min_dev=4.0, min_span=400)

        self.assertTrue(any(
            t.channel == "green" and abs(t.slope - 0.02) < 0.004
            and abs(t.intercept - 300) < 18 for t in tracks), tracks)
        self.assertTrue(any(
            t.channel == "red" and abs(t.slope + 0.015) < 0.004
            and abs(t.intercept - 1150) < 18 for t in tracks), tracks)

    def test_repair_removes_tilted_line_and_keeps_far_pixels(self):
        clean = _gradient(1200, 1600)
        img = clean.copy()
        _tilted(img, 0.02, 300, 1, 14)
        tracks = tilted_stripes.detect_tilted_stripes(
            img, min_dev=4.0, min_span=400)
        out = tilted_stripes.repair_tilted_stripes(img.copy(), tracks)

        corridor = np.zeros(img.shape[:2], bool)
        for y in range(img.shape[0]):
            x = int(round(0.02 * y + 300))
            corridor[y, max(0, x - 40):min(img.shape[1], x + 41)] = True
        self.assertTrue(np.array_equal(out[~corridor], clean[~corridor]))

        band = np.zeros(img.shape[:2], bool)
        for y in range(80, 1120, 40):
            x = int(round(0.02 * y + 300))
            band[y, x - 4:x + 5] = True
        delta = np.abs(out[band].astype(int) - clean[band].astype(int))
        self.assertLess(float(delta.max()), 5)

    def test_vertical_step_is_not_a_tilted_stripe(self):
        img = _gradient(1200, 1600)
        img[:, 800:] = np.clip(img[:, 800:].astype(int) + 20, 0, 255)

        tracks = tilted_stripes.detect_tilted_stripes(
            img, min_dev=4.0, min_span=400)

        self.assertFalse(any(
            abs(t.slope) < 0.005 and abs(t.intercept - 800) < 15
            for t in tracks), tracks)


    def test_photo_border_step_is_not_tracked(self):
        img = _gradient(1200, 1600)
        img[:, 1100:] = 245          # white card border
        img[:, 1098:1100, 0] = 220   # coloured fringe at the junction
        _tilted(img, 0.02, 300, 1, 16)

        tracks = tilted_stripes.detect_tilted_stripes(
            img, min_dev=4.0, min_span=400)

        self.assertFalse(any(
            abs(t.intercept + t.slope * 600 - 1099) < 20 for t in tracks), tracks)
        self.assertTrue(any(
            abs(t.slope - 0.02) < 0.004 for t in tracks), tracks)


class TiltedStripeGateTest(unittest.TestCase):
    def test_faint_tilted_line_is_rejected_by_strength_gate(self):
        img = _gradient(1200, 1600)
        _tilted(img, 0.02, 300, 1, 10)
        _tilted(img, -0.015, 1150, 2, 14)

        tracks = tilted_stripes.detect_tilted_stripes(
            img, min_dev=4.0, min_span=400)
        self.assertFalse(any(
            abs(t.slope - 0.02) < 0.004 and abs(t.intercept - 300) < 18
            for t in tracks), tracks)
        self.assertTrue(any(abs(t.slope + 0.015) < 0.004 for t in tracks),
                        tracks)

        relaxed = tilted_stripes.detect_tilted_stripes(
            img, min_dev=4.0, min_span=400, min_strength=0.0,
            max_step_bad_ratio=1.0)
        self.assertTrue(any(
            abs(t.slope - 0.02) < 0.004 and abs(t.intercept - 300) < 18
            for t in relaxed), relaxed)

    def test_tilted_line_through_busy_content_is_rejected(self):
        img = _gradient(1200, 1600)
        for y0, y1 in ((100, 420), (760, 1120)):
            for x in range(180, 700, 90):
                img[y0:y1, x:x + 40] = np.clip(
                    img[y0:y1, x:x + 40].astype(int) + 55, 0, 255)
        _tilted(img, 0.02, 300, 1, 14)

        tracks = tilted_stripes.detect_tilted_stripes(
            img, min_dev=4.0, min_span=400)
        self.assertFalse(any(
            abs(t.slope - 0.02) < 0.004 and abs(t.intercept - 300) < 18
            for t in tracks), tracks)

        relaxed = tilted_stripes.detect_tilted_stripes(
            img, min_dev=4.0, min_span=400, max_step_bad_ratio=1.0)
        self.assertTrue(any(
            abs(t.slope - 0.02) < 0.004 and abs(t.intercept - 300) < 18
            for t in relaxed), relaxed)

    def test_repair_keeps_pattern_next_to_tilted_line(self):
        h, w = 900, 800
        img = _gradient(h, w)
        for y in range(0, h, 12):
            for x in range(0, w, 12):
                if ((x // 12) + (y // 12)) % 2 == 0:
                    img[y:y + 12, x:x + 12, 1] = np.clip(
                        img[y:y + 12, x:x + 12, 1].astype(int) + 40, 0, 255)
        clean = img.copy()
        _tilted(img, 0.0, 400, 1, 14, width=3)
        stripe = tilted_stripes.TiltedStripe(
            slope=0.0, intercept=400, y0=0, y1=h, width=3,
            strength=14.0, channel="green")

        out = tilted_stripes.repair_tilted_stripes(img.copy(), [stripe])

        band = np.zeros((h, w), bool)
        band[:, 397:404] = True
        delta = np.abs(out[band].astype(int) - clean[band].astype(int))
        self.assertLess(float(delta.max()), 8, "line not repaired")
        outside = ~band
        self.assertTrue(np.array_equal(out[outside], clean[outside]),
                        "repair touched pixels outside the line band")


class ScanLineOrientationTest(unittest.TestCase):
    def test_repairs_vertical_and_horizontal_colored_lines(self):
        h, w = 1400, 1200
        clean = _gradient(h, w)
        img = clean.copy()
        img[449:452, :, 1] = np.clip(
            img[449:452, :, 1].astype(int) + 40, 0, 255)
        img[:, 599:602, 2] = np.clip(
            img[:, 599:602, 2].astype(int) + 40, 0, 255)

        out, stats = lama_component.repair_all_lines(
            img, root="/tmp/negativecutter-no-component")

        self.assertGreater(stats["classicalTracks"], 0)
        horizontal = np.abs(out[449:452, 100:500].astype(int)
                            - clean[449:452, 100:500].astype(int))
        vertical = np.abs(out[100:400, 599:602].astype(int)
                          - clean[100:400, 599:602].astype(int))
        self.assertLess(int(horizontal.max()), 6)
        self.assertLess(int(vertical.max()), 6)
        self.assertTrue(np.array_equal(out[:400, :400], clean[:400, :400]))

    def test_repairs_horizontal_line_tilted_two_and_a_half_degrees(self):
        # A polaroid export turns a drifting scan line horizontal; at 2.4
        # degrees a 256-row segment averages it away.
        h, w = 1600, 2400
        clean = _gradient(h, w)
        img = clean.copy()
        _flatline(img, 0.041, 700, 2, 22, width=2)

        out, stats = lama_component.repair_all_lines(
            img, root="/tmp/negativecutter-no-component")

        self.assertGreater(stats["classicalTracks"], 0)
        band = np.zeros((h, w), bool)
        for x in range(200, w - 200, 40):
            y = int(round(0.041 * x + 700))
            band[y - 3:y + 4, x:x + 4] = True
        delta = np.abs(out[band].astype(int) - clean[band].astype(int))
        self.assertLess(float(delta.max()), 6, "angled line not repaired")
        outside = np.zeros((h, w), bool)
        outside[:, :] = True
        for x in range(0, w, 8):
            y = int(round(0.041 * x + 700))
            outside[max(0, y - 40):y + 41, x:x + 8] = False
        self.assertTrue(np.array_equal(out[outside], clean[outside]),
                        "repair touched pixels far from the line")

    def test_repairs_steep_near_vertical_line(self):
        # An upright polaroid can keep the scanner line at 2.4 degrees: too
        # steep for the strict vertical pass, too vertical for the transposed
        # horizontal one.  It is still a strong, narrow, long track.
        h, w = 1600, 2400
        clean = _gradient(h, w)
        img = clean.copy()
        _tilted(img, 0.041, 700, 2, 20, width=5, y0=200, y1=1320)

        out, stats = lama_component.repair_all_lines(
            img, root="/tmp/negativecutter-no-component")

        self.assertGreater(stats["classicalTracks"], 0)
        band = np.zeros((h, w), bool)
        for y in range(210, 1310, 20):
            x = int(round(0.041 * y + 700))
            band[y:y + 2, x - 3:x + 4] = True
        delta = np.abs(out[band].astype(int) - clean[band].astype(int))
        self.assertLess(float(delta.max()), 6, "steep line not repaired")
        outside = np.ones((h, w), bool)
        for y in range(0, h, 8):
            x = int(round(0.041 * y + 700))
            outside[max(0, y - 40):y + 41, max(0, x - 40):x + 41] = False
        self.assertTrue(np.array_equal(out[outside], clean[outside]),
                        "repair touched pixels far from the line")

    def test_repairs_wide_steep_line_with_strong_evidence(self):
        # A blurred scanner line measures 11-13 px wide; with clearly strong
        # colour evidence it is repaired like the narrow ones.
        h, w = 1600, 2400
        clean = _gradient(h, w)
        img = clean.copy()
        _soft_band(img, 0.041, 700, 2, 32.0, 5.0, 200, 1320)

        out, stats = lama_component.repair_all_lines(
            img, root="/tmp/negativecutter-no-component")

        self.assertGreater(stats["classicalTracks"], 0)
        band = np.zeros((h, w), bool)
        for y in range(210, 1310, 10):
            x = int(round(0.041 * y + 700))
            band[y, x - 6:x + 7] = True
        delta = np.abs(out[band].astype(int) - clean[band].astype(int))
        self.assertLess(float(delta.max()), 6, "wide steep line not repaired")
        outside = np.ones((h, w), bool)
        for y in range(0, h, 8):
            x = int(round(0.041 * y + 700))
            outside[max(0, y - 40):y + 41, max(0, x - 40):x + 41] = False
        self.assertTrue(np.array_equal(out[outside], clean[outside]),
                        "repair touched pixels far from the line")

    def test_wide_steep_line_on_dark_grain_skips_lama(self):
        # A wide (11 px) steep scanner line on a dark, grainy photo is a busy
        # background, so the LaMa component used to fill it in 1024-row blocks
        # and left a residue at a block seam.  It now takes the classical
        # narrow band, which follows the trajectory row by row.
        h, w = 1600, 2400
        clean = _dark_grain(h, w)
        img = _box_band(clean.copy(), 0.041, 700, 2, 34.0, 5, 200, 1320)

        tracks = lama_component._steep_vertical_tracks(img)
        self.assertEqual(len(tracks), 1, tracks)
        track = tracks[0]
        self.assertGreaterEqual(track.width, 11)
        self.assertGreaterEqual(track.strength, 20.0)
        self.assertGreater(_line_residual(img, track), 20.0,
                           "test line is not strong enough to prove a repair")

        def untouched_fill(array, mask, helper, **kwargs):
            return array, 1, int(np.count_nonzero(mask))

        with mock.patch.object(lama_component, "is_installed",
                               return_value=True), \
                mock.patch.object(lama_component, "_fill_mask",
                                  side_effect=untouched_fill):
            out, stats = lama_component.repair_all_lines(img.copy())

        self.assertEqual(stats["lamaChunks"], 0, "wide steep line went to LaMa")
        self.assertGreaterEqual(stats["classicalTracks"], 1)
        self.assertLessEqual(_line_residual(out, track), 3.0,
                             "line residue left on a dark background")
        outside = np.ones((h, w), bool)
        for y in range(0, h, 8):
            x = int(round(0.041 * y + 700))
            outside[max(0, y - 40):y + 41, max(0, x - 40):x + 41] = False
        self.assertTrue(np.array_equal(out[outside], img[outside]),
                        "repair touched pixels far from the line")

        # A 12 px low-contrast band is still detected but not repaired: the
        # wide gate needs strength >= 20, which only a real line clears.
        dark = _dark_grain(h, w, sigma=0.0)
        band = _soft_band(dark, 0.041, 700, 0, 24.0, 5.0, 200, 1320)
        detected = tilted_stripes.detect_tilted_stripes(
            band, min_dev=4.5, min_span_ratio=0.5, min_strength=15.0,
            max_step_bad_ratio=0.8, max_slope=0.06, seg_rows=128)
        self.assertTrue(any(t.width >= 11 and t.strength < 20.0
                            for t in detected), detected)
        before = band.copy()
        out, _stats = lama_component.repair_all_lines(
            band, root="/tmp/negativecutter-no-component")
        self.assertTrue(np.array_equal(out, before),
                        "12 px low-contrast band was repaired")

    def test_wide_low_contrast_colour_band_is_not_a_steep_line(self):
        # Water ripples and colour casts are wide and faint; a wide track
        # needs clearly stronger evidence than a 1-2 px line, so these must
        # stay untouched even though the detector does see them.
        h, w = 1600, 2400
        cases = (
            {"width": 29, "delta": 13},        # hard wide band
            {"width": 3, "delta": 11},         # faint thin band
            {"sigma": 5.0, "amplitude": 20},   # 12 px wide, strength ~16
            {"sigma": 5.0, "amplitude": 24},   # 12 px wide, strength ~19
        )
        for case in cases:
            with self.subTest(**case):
                img = _gradient(h, w)
                if "sigma" in case:
                    _soft_band(img, 0.041, 700, 0, case["amplitude"],
                               case["sigma"], 200, 1320)
                else:
                    _tilted(img, 0.041, 700, 0, case["delta"],
                            width=case["width"], y0=200, y1=1320)
                before = img.copy()

                out, _stats = lama_component.repair_all_lines(
                    img, root="/tmp/negativecutter-no-component")

                self.assertTrue(np.array_equal(out, before),
                                "faint wide band was repaired")
                if "sigma" in case:
                    tracks = tilted_stripes.detect_tilted_stripes(
                        before, min_dev=4.5, min_span_ratio=0.5,
                        min_strength=15.0, max_step_bad_ratio=0.8,
                        max_slope=0.06, seg_rows=128)
                    self.assertTrue(any(t.width >= 11 for t in tracks), tracks)

    def test_smooth_colour_haze_is_not_a_line(self):
        # A wide colour cast is not a 1-2px line: after the local-median
        # baseline its edge looks like a spike, so the detector must also
        # require the raw profile to be back to background a few px away.
        h, w = 1200, 1600
        img = _gradient(h, w).astype(np.int16)
        d = np.abs(np.arange(w, dtype=np.float64) - 800)
        shape = np.clip((45.0 - d) / 40.0, 0, 1)
        shape[d <= 5] = 1.0
        shape *= 1.0 + 0.03 * np.sin(np.arange(w) / 9.0)
        img[:, :, 2] = np.clip(
            img[:, :, 2] + (44.0 * shape)[None, :].astype(np.int16), 0, 255)
        haze = img.astype(np.uint8)

        tracks = tilted_stripes.detect_tilted_stripes(
            haze, min_dev=4.5, min_span=600, min_strength=4.5,
            max_step_bad_ratio=0.8, max_slope=0.06, seg_rows=128)

        self.assertFalse(any(abs(t.intercept + t.slope * 600 - 800) < 25
                             for t in tracks), tracks)

        line = _gradient(h, w)
        _tilted(line, 0.0, 800, 2, 20, width=2)
        tracks = tilted_stripes.detect_tilted_stripes(
            line, min_dev=4.5, min_span=600, min_strength=4.5,
            max_step_bad_ratio=0.8, max_slope=0.06, seg_rows=128)
        self.assertTrue(any(abs(t.intercept + t.slope * 600 - 800) < 8
                            for t in tracks), tracks)


if __name__ == "__main__":
    unittest.main()
