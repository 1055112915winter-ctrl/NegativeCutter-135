"""P0-3 contract tests: absolute pixel constants must scale with pitch/size.

Target behavior (not yet implemented):
  _GAP_REFINE_WALK_MAX=60 / _GAP_REFINE_MAX_SHIFT=50 become pitch-scaled
  (walk_max = clamp(int(pitch*0.05), 30, 400),
   shift_cap = clamp(int(pitch*0.04), 25, 300)).
  _validate_gap_shape / _gap_quality_score replace the fixed +-50/+-200 px
  content windows with mid-frame sampling
  (left ~ [b-0.55p, b-0.35p], right ~ [b+0.35p, b+0.55p], p = pitch).
  analyze_image calls _refine_long_edges with
  search_margin = clamp(int(cross_size*0.02), 25, 150) instead of the
  literal 50.
"""

import inspect
import sys
import unittest
from pathlib import Path

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import negativecutter_core.detector as detector
from negativecutter_core.detector import (
    _gap_quality_score,
    _refine_gap_edges_to_plateau,
    _refine_long_edges,
    _validate_gap_shape,
)


class GapRefineWalkScaleTests(unittest.TestCase):
    def test_gap_refine_walk_scales_with_pitch(self):
        # 6 frames at pitch 4000 on a 64x24000 strip.  Each gap: 80 px flat
        # plateau, then a 120 px linear transition down to flat content.
        # Initial gap edges sit at the inner start of the transition, so the
        # refine walk must travel the full 120 px; the legacy walk_max=60 /
        # shift_cap=50 cannot reach the transition end.
        size = 24000
        pitch = 4000
        plateau_half = 40
        transition = 120
        profile = np.full(size, 102, dtype=np.uint8)  # 0.40 content
        centers = [(k + 1) * pitch for k in range(5)]
        for c in centers:
            for d in range(-plateau_half - transition, plateau_half + transition + 1):
                x = c + d
                ad = abs(d)
                if ad <= plateau_half:
                    profile[x] = 230  # 0.90 plateau
                else:
                    t = (ad - plateau_half) / transition
                    profile[x] = int(round(230 - t * (230 - 102)))
        arr = np.tile(profile, (64, 1))

        edges = [(c - plateau_half, c + plateau_half) for c in centers]
        refined = _refine_gap_edges_to_plateau(arr, True, edges, (0, 64), 64, "peak")

        tol = int(transition * 0.10)
        for (le, re), c in zip(refined, centers):
            with self.subTest(center=c):
                self.assertAlmostEqual(le, c - plateau_half - transition, delta=tol)
                self.assertAlmostEqual(re, c + plateau_half + transition, delta=tol)


class MidFrameSamplingTests(unittest.TestCase):
    SIZE = 6000
    PITCH = 1000

    def _centers(self):
        return [(k + 1) * self.PITCH for k in range(5)]

    def test_validate_gap_shape_midframe_sampling(self):
        # 400 px wide bright gaps: the legacy +-50/+-200 content windows
        # (b-200..b-50, b+50..b+200) fall entirely INSIDE the gap, so the
        # frame reference equals the gap brightness and the score collapses
        # to ~0.  Mid-frame sampling must recover a clearly positive score.
        proj = np.full(self.SIZE, 0.45)
        centers = self._centers()
        for c in centers:
            proj[c - 200:c + 200] = 0.60
        boundaries = [0] + centers + [self.SIZE]
        score = _validate_gap_shape(proj, boundaries, "peak")
        self.assertGreater(score, 0.05)

    def test_gap_quality_score_scales(self):
        # 200 px wide gaps with a bright 200 px halo ringing each gap (e.g.
        # light bleed near the gap).  The legacy +-200 windows sample exactly
        # that halo instead of mid-frame content and see almost no contrast;
        # pitch-scaled mid-frame windows see the true 0.45-vs-0.60 contrast.
        proj = np.full(self.SIZE, 0.45)
        gap_edges = []
        for c in self._centers():
            proj[c - 300:c - 100] = 0.58
            proj[c + 100:c + 300] = 0.58
            proj[c - 100:c + 100] = 0.60
            gap_edges.append((c - 100, c + 100))
        score = _gap_quality_score(proj, gap_edges, "peak")
        self.assertGreater(score, 0.15)


class RefineLongEdgesMarginTests(unittest.TestCase):
    def test_refine_long_edges_margin_scales(self):
        # Sentinel (a): an explicit search_margin=80 must find a true edge
        # 70 px away from the previous estimate.  Green before and after.
        scan = 24000
        cross = 2000
        rng = np.random.default_rng(0)
        arr = np.full((cross, scan), 30, dtype=np.uint8)
        content = 100 + rng.integers(-10, 11, (1600, scan))
        arr[200:1800, :] = content

        chosen_edges = [
            (3900, 4100), (7900, 8100), (11900, 12100),
            (15900, 16100), (19900, 20100),
        ]
        # median frame dim 3800 -> target_span 1600 with aspect 2.375.
        refined = _refine_long_edges(
            arr, True, chosen_edges, (130, 1800),
            aspect_ratio=2.375, search_margin=80,
        )
        self.assertIsNotNone(refined)
        near, far = refined
        self.assertAlmostEqual(near, 200, delta=5)
        self.assertAlmostEqual(far, 1800, delta=5)

    def test_analyze_image_call_site_scales_margin(self):
        # (b) the analyze_image call site must not pin search_margin to the
        # absolute constant 50.
        src = inspect.getsource(detector.analyze_image)
        self.assertNotIn(
            "search_margin=50",
            src,
            "analyze_image still calls _refine_long_edges with the absolute "
            "literal search_margin=50",
        )


if __name__ == "__main__":
    unittest.main()
