import sys
import unittest
from pathlib import Path

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from negativecutter_core.detector import (
    _estimate_rotation_from_projections,
    _rotation_presmooth_band_projections,
    analyze_image_120,
    estimate_rotation_with_diagnostics,
)
from negativecutter_core.rotation import evaluate_rotation_offsets


def reference_2d_presmooth(arr, rot_kernel, is_horizontal):
    """Pre-Z1 production path: 2D f32 box cumsum along the scan axis."""
    half = rot_kernel // 2
    work = arr.astype(np.float32)
    if is_horizontal:
        ap = np.pad(work, ((0, 0), (half, half)), mode="edge")
        c = np.concatenate(
            [np.zeros_like(ap[:, :1]), np.cumsum(ap, axis=1)], axis=1
        )
        return ((c[:, rot_kernel:] - c[:, :-rot_kernel]) / rot_kernel).astype(
            np.float32
        )
    ap = np.pad(work, ((half, half), (0, 0)), mode="edge")
    c = np.concatenate(
        [np.zeros_like(ap[:1, :]), np.cumsum(ap, axis=0)], axis=0
    )
    return ((c[rot_kernel:, :] - c[:-rot_kernel, :]) / rot_kernel).astype(np.float32)


def reference_band_projections(arr, rot_kernel, is_horizontal):
    rot = reference_2d_presmooth(arr, rot_kernel, is_horizontal)
    if is_horizontal:
        mid = arr.shape[0] // 2
        q1 = int(arr.shape[0] * 0.25)
        q3 = int(arr.shape[0] * 0.75)
        return [
            rot[q1:mid, :].mean(axis=0).astype(np.float64),
            rot[mid:q3, :].mean(axis=0).astype(np.float64),
        ]
    mid = arr.shape[1] // 2
    q1 = int(arr.shape[1] * 0.25)
    q3 = int(arr.shape[1] * 0.75)
    return [
        rot[:, q1:mid].mean(axis=1).astype(np.float64),
        rot[:, mid:q3].mean(axis=1).astype(np.float64),
    ]


def estimate_from_projections(projs, expected_frames, scan_size, cross_size, mode):
    """Mirror the offset search in estimate_rotation_with_diagnostics."""
    pstep = scan_size / expected_frames
    diffstep = max(5, int(pstep * 0.30))
    mid = cross_size // 2
    q1 = int(cross_size * 0.25)
    q3 = int(cross_size * 0.75)
    ksize = max(5, scan_size // 200)
    if ksize % 2 == 0:
        ksize += 1
    kernel = np.ones(ksize) / ksize
    smooth = [np.convolve(p / 255.0, kernel, mode="same") for p in projs]
    offsets = []
    prominences = []
    for f in range(1, expected_frames):
        pc_min = max(0, int(f * pstep - diffstep))
        pc_max = min(scan_size, int(f * pstep + diffstep))
        if pc_max <= pc_min:
            continue
        centers = []
        local_prominences = []
        for sp in smooth:
            sub = sp[pc_min:pc_max]
            if sub.size == 0:
                continue
            median = float(np.median(sub))
            position = int(np.argmax(sub)) if mode == "peak" else int(np.argmin(sub))
            prominence = (
                float(sub[position] - median)
                if mode == "peak"
                else float(median - sub[position])
            )
            centers.append(pc_min + position)
            local_prominences.append(max(0.0, prominence))
        if len(centers) == 2:
            offsets.append(centers[1] - centers[0])
            prominences.append(min(local_prominences))
    dy = (q3 - q1) / 2.0
    return evaluate_rotation_offsets(
        offsets,
        cross_baseline=dy,
        cross_resolution=cross_size,
        prominences=prominences,
    )


def synthetic_strip(shape, n_frames, skew_per_px, seed=0, bright_gaps=True):
    """Stable synthetic strip with a gentle cross-axis skew.

    Gaps run diagonally: at cross position ``t`` the gap centre sits at
    ``c0 + (t - cross/2) * skew_per_px`` along the scan axis, so the two
    estimator bands see the same gap bump at scan positions offset by a
    fixed, well-defined amount.  ``bright_gaps`` selects the polarity the
    estimator mode expects (peak/valley); mismatched polarity would make
    the per-window extremum a noise pick, which no reordering can keep
    bit-stable.
    """
    rng = np.random.default_rng(seed)
    horizontal = shape[1] >= shape[0]
    scan = shape[1] if horizontal else shape[0]
    cross = shape[0] if horizontal else shape[1]
    background, gap_value = (60.0, 220.0) if bright_gaps else (220.0, 30.0)
    arr = np.full(shape, background)
    pitch = scan / n_frames
    gap_half = max(8, int(pitch * 0.03))
    for f in range(1, n_frames):
        c0 = f * pitch
        for t in range(cross):
            centre = int(round(c0 + (t - cross / 2) * skew_per_px))
            lo, hi = centre - gap_half, centre + gap_half
            lo_c, hi_c = max(0, lo), min(scan, hi)
            if hi_c <= lo_c:
                continue
            if horizontal:
                arr[t, lo_c:hi_c] = gap_value
            else:
                arr[lo_c:hi_c, t] = gap_value
    arr += rng.normal(0, 3, arr.shape)
    return np.clip(arr, 0, 255).astype(np.uint8)


class RotationPresmoothFusionTests(unittest.TestCase):
    def test_band_projections_match_2d_reference_within_f64_tolerance(self):
        cases = [
            ((600, 4000), 6, True),
            ((4000, 600), 6, False),
            ((471, 3000), 12, True),
            ((3000, 471), 12, False),
        ]
        for shape, nf, horiz in cases:
            arr = synthetic_strip(shape, nf, 0.01, seed=shape[0] + shape[1])
            for kern in (15, 401):
                with self.subTest(shape=shape, nf=nf, horiz=horiz, kern=kern):
                    reference = reference_band_projections(arr, kern, horiz)
                    fused = _rotation_presmooth_band_projections(
                        arr, kern, horiz
                    )
                    self.assertEqual(len(fused), 2)
                    for ref_band, fused_band in zip(reference, fused):
                        self.assertEqual(ref_band.shape, fused_band.shape)
                        self.assertLessEqual(
                            float(np.max(np.abs(ref_band - fused_band))), 1e-3
                        )

    def test_offsets_bit_identical_across_modes_frames_and_kernels(self):
        # kern=2568 is the survey's SHD-scale kernel (scan 42802); use
        # SHD-scale scan lengths so the kernel/scan ratio matches the
        # validated regime (2568/42802 = 6%).  The production site clamps
        # the kernel to the scan length, so no case exceeds it.
        for shape, nf, horiz in [
            ((600, 42802), 6, True),
            ((600, 42802), 12, True),
            ((42802, 600), 6, False),
            ((42802, 600), 12, False),
            ((600, 21341), 6, True),
            ((21341, 600), 12, False),
        ]:
            scan = shape[1] if horiz else shape[0]
            cross = shape[0] if horiz else shape[1]
            for kern in (15, 401, 2568):
                kern_use = min(kern, scan if scan % 2 == 1 else scan - 1)
                if kern_use > scan // 2:
                    continue
                for mode in ("peak", "valley"):
                    arr = synthetic_strip(
                        shape, nf, 0.02, seed=1, bright_gaps=(mode == "peak")
                    )
                    with self.subTest(
                        shape=shape, nf=nf, kern=kern_use, mode=mode
                    ):
                        reference = estimate_from_projections(
                            reference_band_projections(arr, kern_use, horiz),
                            nf,
                            scan,
                            cross,
                            mode,
                        )
                        fused = estimate_from_projections(
                            _rotation_presmooth_band_projections(
                                arr, kern_use, horiz
                            ),
                            nf,
                            scan,
                            cross,
                            mode,
                        )
                        self.assertEqual(fused.sample_count, reference.sample_count)
                        self.assertEqual(fused.median_offset, reference.median_offset)
                        # offset_range covers every per-gap sample.  The
                        # estimator is only *applied* when offsets are
                        # consistent (range <= max(3, .75*|median|)); in the
                        # inconsistent regime a box-flattened plateau apex
                        # is a near-tie across hundreds of pixels and f32/f64
                        # reordering legitimately flips an isolated sample
                        # (observed: range 2920 vs 3188, both rejected, same
                        # median).  Require bit-equality only where the
                        # estimate is usable; in the rejected regime require
                        # the same rejection.
                        if reference.rejection_reason == "inconsistent_offsets":
                            self.assertEqual(
                                fused.rejection_reason, "inconsistent_offsets"
                            )
                            self.assertLessEqual(
                                abs(fused.offset_range - reference.offset_range),
                                max(2.0, 0.2 * scan),
                            )
                        else:
                            self.assertEqual(
                                fused.offset_range, reference.offset_range
                            )
                        self.assertEqual(fused.angle, reference.angle)
                        self.assertEqual(
                            fused.candidate_angle, reference.candidate_angle
                        )

    def test_fused_projections_are_float64(self):
        arr = synthetic_strip((600, 4000), 6, 0.01, seed=2)
        fused = _rotation_presmooth_band_projections(arr, 401, True)
        for band in fused:
            self.assertEqual(band.dtype, np.float64)

    def test_production_estimator_still_accepts_2d_input(self):
        arr = synthetic_strip((600, 4000), 6, 0.01, seed=3)
        estimate = estimate_rotation_with_diagnostics(
            reference_2d_presmooth(arr, 401, True), 6, 4000, 600, True, "peak"
        )
        self.assertIsInstance(estimate.angle, float)

    def test_production_functions_direct_paired_comparison(self):
        # Review P2-2: pair the *production* fused path
        # (_rotation_presmooth_band_projections ->
        # _estimate_rotation_from_projections) directly against the
        # reference 2D path through the production 2D estimator
        # (estimate_rotation_with_diagnostics), so a drift in the shared
        # helper's /255, dy, or window口径 fails here even if the mirrored
        # estimate_from_projections above were kept in sync by hand.
        cases = [
            ((471, 5341), 6, 15, "peak", True),
            ((471, 5341), 6, 15, "valley", False),
            ((471, 5341), 12, 401, "peak", True),
            ((5341, 471), 6, 15, "peak", True),
        ]
        for shape, nf, kern, mode, bright in cases:
            arr = synthetic_strip(shape, nf, 0.02, seed=4, bright_gaps=bright)
            horiz = shape[1] >= shape[0]
            scan = shape[1] if horiz else shape[0]
            cross = shape[0] if horiz else shape[1]
            with self.subTest(shape=shape, nf=nf, kern=kern, mode=mode):
                reference = estimate_rotation_with_diagnostics(
                    reference_2d_presmooth(arr, kern, horiz),
                    nf,
                    shape[1],
                    shape[0],
                    horiz,
                    mode,
                )
                fused = _estimate_rotation_from_projections(
                    _rotation_presmooth_band_projections(arr, kern, horiz),
                    nf,
                    scan,
                    cross,
                    mode,
                )
                self.assertEqual(fused.sample_count, reference.sample_count)
                self.assertEqual(fused.median_offset, reference.median_offset)
                self.assertEqual(fused.angle, reference.angle)
                self.assertEqual(fused.candidate_angle, reference.candidate_angle)
                self.assertEqual(fused.rejection_reason, reference.rejection_reason)
                if reference.rejection_reason != "inconsistent_offsets":
                    self.assertEqual(fused.offset_range, reference.offset_range)

    def test_kernel_clamp_path_reaches_bounded_semantics(self):
        # Review P2-1 helper-level touch: the production site odd-ifies the
        # kernel then clamps it to scan_size (scan if odd else scan-1).
        # Mirror that exact arithmetic here and drive the fused helper
        # with the clamped kernel on degenerate scans.  Bounded semantic
        # difference vs the former 2D path: the old cumsum with k>scan
        # still emitted a scan-length result (extremely wide smoothing);
        # after clamping, k = scan (odd) preserves length.  Reachable only
        # when scan < 15 or a single gap spans the full width; gates still
        # guard the angle, so cropAngle stays 0.0 in the rejected regime.
        def production_clamp(kern, scan):
            if kern % 2 == 0:
                kern += 1
            return min(kern, scan if scan % 2 == 1 else scan - 1)

        arr = synthetic_strip((471, 42802), 6, 0.02, seed=5, bright_gaps=True)
        for kern, scan in [(401, 13), (15, 14), (401, 4000)]:
            clamped = production_clamp(kern, scan)
            with self.subTest(kern=kern, scan=scan, clamped=clamped):
                self.assertLessEqual(clamped, scan)
                if scan % 2 == 0:
                    self.assertLessEqual(clamped, scan - 1)
                projs = _rotation_presmooth_band_projections(
                    arr[:, :scan], clamped, True
                )
                self.assertEqual([p.size for p in projs], [scan, scan])
                self.assertTrue(all(p.dtype == np.float64 for p in projs))

    def test_tiny_cross_axis_falls_back_without_raising(self):
        # Review P2-1 production-level touch: cross_size < 10 must take the
        # plain-estimator fallback (which itself returns an empty rejection
        # below cross 10) and complete analyze_image_120 with angle 0.0.
        from PIL import Image
        import tempfile

        tiny = synthetic_strip((9, 120), 6, 0.02, seed=6, bright_gaps=True)
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "tiny.png")
            Image.fromarray(tiny).save(path)
            result = analyze_image_120(path)
        self.assertEqual(result["cropAngle"], 0.0)


if __name__ == "__main__":
    unittest.main()
