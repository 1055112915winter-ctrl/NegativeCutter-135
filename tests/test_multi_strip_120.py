import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import numpy as np
import cv2
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from negativecutter_core import detector
from negativecutter_core.multi_strip import detect_multi_strip_120


# Physical dimensions (mm): (strip_mm, image_cross_mm, frame_along_mm)
GEOM_MM = {
    "645": (61.5, 56.0, 41.5),
    "6x6": (61.5, 56.0, 56.0),
    "6x7": (61.5, 56.0, 70.0),
    "6x8": (61.5, 56.0, 76.0),
    "6x9": (61.5, 56.0, 84.0),
}


def _make_texture(h, w, rng):
    """Structured frame content with mid-level brightness and varied texture."""
    base = np.zeros((h, w), dtype=np.float32)
    ny, nx = max(3, h // 24), max(3, w // 24)
    coarse = rng.uniform(60, 190, size=(ny, nx)).astype(np.float32)
    base = cv2.resize(coarse, (w, h), interpolation=cv2.INTER_CUBIC)
    fine = rng.normal(0, 14, size=(h, w)).astype(np.float32)
    return np.clip(base + fine, 25, 210).astype(np.uint8)


def make_strip(code, n_frames, seed=0, px_per_mm=12.0, base_level=226, gap_mm=3.0):
    strip_mm, cross_mm, along_mm = GEOM_MM[code]
    t_px = int(round(strip_mm * px_per_mm))
    cross_px = int(round(cross_mm * px_per_mm))
    along_px = int(round(along_mm * px_per_mm))
    gap_px = int(round(gap_mm * px_per_mm))
    margin_px = int(round(14.0 * px_per_mm))
    total_len = 2 * margin_px + n_frames * along_px + (n_frames - 1) * gap_px
    strip = np.full((t_px, total_len), base_level, dtype=np.uint8)
    rng = np.random.default_rng(seed)
    y0 = (t_px - cross_px) // 2
    x = margin_px
    gt = []
    for _ in range(n_frames):
        patch = _make_texture(cross_px, along_px, rng)
        x0 = int(round(x))
        strip[y0:y0 + cross_px, x0:x0 + along_px] = patch
        gt.append((x0, x0 + along_px, y0, y0 + cross_px))
        x += along_px + gap_px
    return strip, gt


def compose_bands(bands_with_gt, stack_axis=0, gap_px=120, pad=120, bg=235, angles=None):
    """Compose horizontal strips (stack_axis=0 -> stacked along Y) or vertical (stack_axis=1 -> stacked along X)."""
    prepared = []
    for i, (strip, gt) in enumerate(bands_with_gt):
        if stack_axis == 1:
            arr = np.ascontiguousarray(np.rot90(strip, 1))
            # map original (x, y) -> rot90 CCW (x' = y, y' = W - 1 - x)
            w_orig = strip.shape[1]
            gt_local = []
            for gx0, gx1, gy0, gy1 in gt:
                cs = [(gy0, w_orig - 1 - gx0), (gy0, w_orig - 1 - gx1),
                      (gy1, w_orig - 1 - gx0), (gy1, w_orig - 1 - gx1)]
                xs = [p[0] for p in cs]
                ys = [p[1] for p in cs]
                gt_local.append((min(xs), max(xs), min(ys), max(ys)))
        else:
            arr = strip
            gt_local = list(gt)

        a = (angles[i] if angles else 0.0) or 0.0
        h, w = arr.shape
        m_rot = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), a, 1.0)
        cos_a, sin_a = abs(m_rot[0, 0]), abs(m_rot[0, 1])
        nw = int(round(h * sin_a + w * cos_a))
        nh = int(round(h * cos_a + w * sin_a))
        m_rot[0, 2] += nw / 2.0 - w / 2.0
        m_rot[1, 2] += nh / 2.0 - h / 2.0
        rotated = cv2.warpAffine(arr, m_rot, (nw, nh), flags=cv2.INTER_LINEAR,
                                 borderMode=cv2.BORDER_CONSTANT, borderValue=int(bg))
        prepared.append((rotated, m_rot, gt_local, arr.shape[1], arr.shape[0]))

    n = len(prepared)
    placements = []
    if stack_axis == 0:
        max_w = max(p[0].shape[1] for p in prepared)
        total_h = sum(p[0].shape[0] for p in prepared) + gap_px * (n - 1) + 2 * pad
        canvas = np.full((total_h, max_w + 2 * pad), bg, dtype=np.uint8)
        y = pad
        for rot, m_rot, gt_local, bw, bh in prepared:
            x = pad + (max_w - rot.shape[1]) // 2
            canvas[y:y + rot.shape[0], x:x + rot.shape[1]] = rot
            placements.append((x, y, m_rot, gt_local))
            y += rot.shape[0] + gap_px
    else:
        max_h = max(p[0].shape[0] for p in prepared)
        total_w = sum(p[0].shape[1] for p in prepared) + gap_px * (n - 1) + 2 * pad
        canvas = np.full((max_h + 2 * pad, total_w), bg, dtype=np.uint8)
        x = pad
        for rot, m_rot, gt_local, bw, bh in prepared:
            y = pad + (max_h - rot.shape[0]) // 2
            canvas[y:y + rot.shape[0], x:x + rot.shape[1]] = rot
            placements.append((x, y, m_rot, gt_local))
            x += rot.shape[1] + gap_px

    gt_out = []
    for x_off, y_off, m_rot, gt_local in placements:
        for gx0, gx1, gy0, gy1 in gt_local:
            corners = np.array([[gx0, gy0, 1.0], [gx1, gy0, 1.0],
                                [gx1, gy1, 1.0], [gx0, gy1, 1.0]])
            rc = (m_rot @ corners.T).T + np.array([x_off, y_off])
            gt_out.append((float(rc[:, 0].min()), float(rc[:, 1].min()),
                           float(rc[:, 0].max()), float(rc[:, 1].max())))
    return canvas, gt_out


def _iou(box1, box2):
    x0, y0, x1, y1 = box1
    gx0, gy0, gx1, gy1 = box2
    ix0, iy0 = max(x0, gx0), max(y0, gy0)
    ix1, iy1 = min(x1, gx1), min(y1, gy1)
    inter = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
    union = (x1 - x0) * (y1 - y0) + (gx1 - gx0) * (gy1 - gy0) - inter
    return inter / union if union > 0 else 0.0


def _match_ious(frames, gt_boxes):
    pb = [(f["left"], f["top"], f["right"], f["bottom"]) for f in frames]
    rem = list(range(len(gt_boxes)))
    ious = []
    for p in pb:
        pcx, pcy = (p[0] + p[2]) / 2.0, (p[1] + p[3]) / 2.0
        bj = min(rem, key=lambda j: ((gt_boxes[j][0] + gt_boxes[j][2]) / 2.0 - pcx) ** 2
                 + ((gt_boxes[j][1] + gt_boxes[j][3]) / 2.0 - pcy) ** 2)
        rem.remove(bj)
        ious.append(_iou(p, gt_boxes[bj]))
    return ious


class MultiStrip120Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bands_66 = [make_strip("6x6", 6, seed=s) for s in (11, 12)]
        cls.bands_645 = [make_strip("645", 8, seed=s) for s in (21, 22)]

    def test_direct_6x6_double_row_detection_and_geometry(self):
        canvas, gt = compose_bands(self.bands_66, stack_axis=0, bg=235)
        out = detect_multi_strip_120(canvas, film_format="6x6")
        self.assertIsNotNone(out)
        self.assertEqual(out["frameCount"], 12)
        self.assertTrue(out["debug"].get("multiStrip"))
        self.assertEqual(out["debug"].get("bandCount"), 2)
        self.assertEqual(len(out["frames"]), 12)
        ious = _match_ious(out["frames"], gt)
        self.assertGreater(float(np.median(ious)), 0.85, f"median IoU too low: {ious}")
        # Reading order: first band top region, then second band below
        tops_band0 = [f["top"] for f in out["frames"][:6]]
        tops_band1 = [f["top"] for f in out["frames"][6:]]
        self.assertLess(max(tops_band0), min(tops_band1))
        for f in out["frames"]:
            self.assertTrue(0.0 <= f["relativeTop"] < f["relativeBottom"] <= 1.0)
            self.assertTrue(0.0 <= f["relativeLeft"] < f["relativeRight"] <= 1.0)

    def test_weak_contrast_gaps_restored_by_pitch_grid(self):
        # Bright frames close to base brightness weaken local gap dip so some
        # gaps drop out of initial candidates; the pitch grid must restore them.
        def weak_band(seed):
            strip, gt = make_strip("6x6", 6, seed=seed, gap_mm=3.0)
            # Lift frames 1 and 4 close to the 226 base level to suppress dip contrast.
            for fi in (0, 3):
                x0, x1, y0, y1 = gt[fi]
                lifted = np.clip(strip[y0:y1, x0:x1].astype(np.int32) + 52, 0, 224)
                strip[y0:y1, x0:x1] = lifted.astype(np.uint8)
            return strip

        bands = [(weak_band(101), []), (weak_band(102), [])]
        canvas, _ = compose_bands(bands, stack_axis=0, bg=245)
        out = detect_multi_strip_120(canvas, film_format="6x6")
        self.assertIsNotNone(out)
        self.assertEqual(out["frameCount"], 12)

    def test_vertical_side_by_side_storage(self):
        canvas, gt = compose_bands(self.bands_66, stack_axis=1, bg=20)
        out = detect_multi_strip_120(canvas, film_format="6x6")
        self.assertIsNotNone(out)
        self.assertEqual(out["frameCount"], 12)
        self.assertFalse(out["debug"]["stripIsHorizontal"])
        ious = _match_ious(out["frames"], gt)
        self.assertGreater(float(np.median(ious)), 0.85)

    def test_different_band_angles_have_per_frame_crop_angle(self):
        canvas, _gt = compose_bands(
            self.bands_66, stack_axis=0, bg=20, angles=[0.8, -0.7]
        )
        out = detect_multi_strip_120(canvas, film_format="6x6")
        self.assertIsNotNone(out)
        self.assertEqual(out["frameCount"], 12)
        angles0 = [f["cropAngle"] for f in out["frames"][:6]]
        angles1 = [f["cropAngle"] for f in out["frames"][6:]]
        # OpenCV cv_ang=+0.8 corresponds to LR cropAngle ~ -0.8; cv_ang=-0.7 -> +0.7
        self.assertAlmostEqual(float(np.median(angles0)), -0.8, delta=0.35)
        self.assertAlmostEqual(float(np.median(angles1)), 0.7, delta=0.35)

    def test_tilted_bands_frame_boxes_match_ground_truth(self):
        for angles, expected_crop_angles in (
            ((0.9, -1.3), (-0.9, 1.3)),
            ((-2.2, 1.6), (2.2, -1.6)),
        ):
            for code, nf in (("6x6", 6), ("645", 8)):
                bands = [make_strip(code, nf, seed=101), make_strip(code, nf, seed=202)]
                for stack_axis in (0, 1):
                    canvas, gt = compose_bands(
                        bands, stack_axis=stack_axis, angles=list(angles)
                    )
                    out = detect_multi_strip_120(canvas, film_format=code)
                    self.assertIsNotNone(out, f"angles={angles} {code} axis={stack_axis}")
                    self.assertEqual(out["frameCount"], 2 * nf)
                    ious = _match_ious(out["frames"], gt)
                    self.assertGreaterEqual(
                        min(ious), 0.85,
                        f"angles={angles} {code} axis={stack_axis} ious={ious}",
                    )
                    if stack_axis == 0:
                        half = len(out["frames"]) // 2
                        med0 = float(np.median([f["cropAngle"] for f in out["frames"][:half]]))
                        med1 = float(np.median([f["cropAngle"] for f in out["frames"][half:]]))
                        self.assertAlmostEqual(med0, expected_crop_angles[0], delta=0.3)
                        self.assertAlmostEqual(med1, expected_crop_angles[1], delta=0.3)

    def test_auto_120_format_selects_6x6_and_645(self):
        for code, bands in (("6x6", self.bands_66), ("645", self.bands_645)):
            canvas, _ = compose_bands(bands, stack_axis=0, bg=235)
            out = detect_multi_strip_120(canvas, film_format=None)
            self.assertIsNotNone(out, f"auto multi failed for {code}")
            self.assertEqual(out["frameCount"], 12 if code == "6x6" else 16)
            self.assertEqual(out["debug"]["filmFormat"], code)

    def test_other_120_formats_explicit(self):
        for code, nf in (("6x7", 4), ("6x8", 4), ("6x9", 3)):
            bands = [make_strip(code, nf, seed=s) for s in (31, 32)]
            canvas, gt = compose_bands(bands, stack_axis=0, bg=235)
            out = detect_multi_strip_120(canvas, film_format=code)
            self.assertIsNotNone(out, f"multi failed for {code}")
            self.assertEqual(out["frameCount"], 2 * nf)
            ious = _match_ious(out["frames"], gt)
            self.assertGreater(float(np.median(ious)), 0.85)


class MultiStripAnalyzeImageIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="nc_multi120_")
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, arr, name, fmt=None):
        p = self.dir / name
        Image.fromarray(arr, mode="L").save(p, format=fmt)
        return str(p)

    def test_non_fff_tif_and_jpg_end_to_end(self):
        bands = [make_strip("6x6", 6, seed=s) for s in (41, 42)]
        canvas, _gt = compose_bands(bands, stack_axis=0, bg=235)
        for ext, fmt in ((".tif", "TIFF"), (".jpg", "JPEG"), (".png", "PNG")):
            path = self._write(canvas, f"double_6x6{ext}", fmt)
            res = detector.analyze_image(
                path, expected_frames=0, film_format="6x6", aspect_ratio=1.0
            )
            self.assertEqual(res.get("frameCount"), 12, f"{ext}: {res.get('debug')}")
            self.assertTrue(res.get("debug", {}).get("multiStrip"))

    def test_auto_routed_image_supports_multi_120(self):
        bands = [make_strip("6x6", 6, seed=s) for s in (43, 44)]
        canvas, _gt = compose_bands(bands, stack_axis=0, bg=235)
        path = self._write(canvas, "auto_double.tif", "TIFF")
        res = detector.analyze_image(
            path, expected_frames=0, film_format=None, aspect_ratio=None
        )
        self.assertEqual(res.get("frameCount"), 12)
        self.assertTrue(res.get("debug", {}).get("multiStrip"))

    def test_lr_style_thumb_plus_fff_original_refines_on_original(self):
        sys.path.insert(0, str(ROOT / "tests"))
        from test_fff_loading import write_test_tiff

        bands = [make_strip("6x6", 6, seed=s) for s in (43, 44)]
        canvas, gt = compose_bands(bands, stack_axis=0, bg=235)
        g16 = canvas.astype(np.uint16) * 257
        rgb16 = np.stack([g16, g16, g16], axis=-1)
        fff_path = self.dir / "original_6x2.fff"
        write_test_tiff(str(fff_path), [{"data": rgb16}], byte_order=">")

        h0, w0 = canvas.shape
        thumb_w = 1400
        thumb_h = int(round(h0 * thumb_w / w0))
        thumb_img = Image.fromarray(canvas, mode="L").resize((thumb_w, thumb_h), Image.Resampling.BILINEAR)
        thumb_path = self.dir / "thumb.tif"
        thumb_img.save(thumb_path, format="TIFF")

        res = detector.analyze_image(
            str(thumb_path), expected_frames=0, original_path=str(fff_path),
            film_format="6x6", aspect_ratio=1.0,
        )
        self.assertEqual(res["sourceWidth"], thumb_w)
        self.assertEqual(res["sourceHeight"], thumb_h)
        self.assertTrue(res.get("debug", {}).get("isHorizontal"))
        self.assertTrue(res.get("debug", {}).get("multiStrip"))
        self.assertEqual(res["frameCount"], 12)
        self.assertEqual(len(res["frames"]), 12)
        for f in res["frames"]:
            self.assertTrue(0 <= f["left"] < f["right"] <= thumb_w)
            self.assertTrue(0 <= f["top"] < f["bottom"] <= thumb_h)
        # relative coords must match GT in original space
        gt_rel = [(b[0] / w0, b[1] / h0, b[2] / w0, b[3] / h0) for b in gt]
        pb = [(f["relativeLeft"], f["relativeTop"], f["relativeRight"], f["relativeBottom"]) for f in res["frames"]]
        ious = []
        rem = list(range(len(gt_rel)))
        for p in pb:
            pcx, pcy = (p[0] + p[2]) / 2, (p[1] + p[3]) / 2
            bj = min(rem, key=lambda j: ((gt_rel[j][0] + gt_rel[j][2]) / 2 - pcx) ** 2 + ((gt_rel[j][1] + gt_rel[j][3]) / 2 - pcy) ** 2)
            rem.remove(bj)
            best = gt_rel[bj]
            ix0, iy0 = max(p[0], best[0]), max(p[1], best[1])
            ix1, iy1 = min(p[2], best[2]), min(p[3], best[3])
            inter = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
            union = (p[2] - p[0]) * (p[3] - p[1]) + (best[2] - best[0]) * (best[3] - best[1]) - inter
            ious.append(inter / union if union > 0 else 0.0)
        self.assertGreater(float(np.median(ious)), 0.85)

    def test_expected_frame_count_mismatch_sets_needs_review(self):
        bands = [make_strip("6x6", 6, seed=s) for s in (45, 46)]
        canvas, _gt = compose_bands(bands, stack_axis=0, bg=235)
        path = self._write(canvas, "mismatch.tif", "TIFF")
        res_bad = detector.analyze_image(
            path, expected_frames=11, film_format="6x6", aspect_ratio=1.0
        )
        self.assertEqual(res_bad["frameCount"], 12)
        self.assertTrue(res_bad.get("needsReview"))
        self.assertTrue(res_bad["debug"].get("expectedFramesMismatch"))

        res_ok = detector.analyze_image(
            path, expected_frames=12, film_format="6x6", aspect_ratio=1.0
        )
        self.assertEqual(res_ok["frameCount"], 12)
        self.assertFalse(res_ok["debug"].get("expectedFramesMismatch", False))

    def test_single_strips_fall_back_to_legacy_120(self):
        singles = [
            (make_strip("6x6", 6, seed=51)[0], "6x6", 1.0),
            (make_strip("645", 8, seed=52)[0], "645", 4 / 3),
            (np.ascontiguousarray(np.rot90(make_strip("6x6", 6, seed=53)[0], 1)), "6x6", 1.0),
        ]
        for arr, ff, ar in singles:
            path = self._write(arr, f"single_{ff}_{arr.shape[1]}.tif", "TIFF")
            res = detector.analyze_image(
                path, expected_frames=0, film_format=ff, aspect_ratio=ar
            )
            self.assertFalse(
                res.get("debug", {}).get("multiStrip", False),
                f"single strip misclassified as multi: {ff}",
            )

    def test_real_120_fixtures_keep_single_pipeline(self):
        for fname in ("Untitled (3).tif", "未标题(1).tif"):
            p = ROOT / "test_files" / fname
            if not p.is_file():
                continue
            res = detector.analyze_image(
                str(p), expected_frames=0, original_path=str(p), aspect_ratio=None
            )
            self.assertFalse(res.get("debug", {}).get("multiStrip", False))
            self.assertEqual(res.get("frameCount"), 4)

    def test_explicit_35mm_never_enters_multi_120(self):
        bands = [make_strip("6x6", 6, seed=61) for s in (61, 62)]
        canvas, _gt = compose_bands(bands, stack_axis=0, bg=235)
        path = self._write(canvas, "forced_35mm.tif", "TIFF")
        with unittest.mock.patch(
            "negativecutter_core.multi_strip.detect_multi_strip_120"
        ) as m:
            detector.analyze_image(
                path, expected_frames=6, film_format="35mm", aspect_ratio=3 / 2
            )
            m.assert_not_called()


if __name__ == "__main__":
    unittest.main()
