"""P1-1 contract tests: joint pairwise boundary refinement for the 135 pipeline.

Target behavior (not yet implemented):
  New function ``_refine_boundary_pairs(proj, gap_edges, expected_frames, size,
  mode)`` runs after ``gap_edges_from_boundaries`` (wired into
  ``_analyze_single_config``) and jointly re-fits each gap's ``(le, re)`` under
  a combined objective: walk cost plus a penalty for deviating from the median
  frame width.  A local artefact (dark stain) that drags one naive plateau-walk
  edge inward must be pulled back to the physical gap boundary, and the frame
  width spread must improve.

Red-state note: ``_refine_boundary_pairs`` does not exist yet, so both tests
fail with "not implemented" assertion messages (guarded import, no collection
error).  The second test is the clean-strip sentinel that must stay green once
the function lands.
"""

import sys
import unittest
from pathlib import Path

import numpy as np
from hypothesis import given, strategies as st


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from negativecutter_core.detector import gap_edges_from_boundaries
from negativecutter_core import detector

try:
    from negativecutter_core.detector import _refine_boundary_pairs
except ImportError:  # P1-1 not implemented yet — tests fail with a clear message
    _refine_boundary_pairs = None


SIZE = 6000
FRAMES = 6
PLATEAU_HALF = 30
TRANSITION = 40
PLATEAU = 0.65
CONTENT = 0.45
STAIN_OFFSET = 18  # px right of gap3 centre; inside the plateau half-width
STAIN_WIDTH = 6
STAIN_LEVEL = 0.50


def make_projection(stain=False, seed=7):
    """6-frame projection: linear plateau->content transitions, ±3/255 gap texture.

    With ``stain=True`` a dark blob sits at gap3 centre +18..+23 px, inside the
    plateau half-width (30), so the naive plateau walk stops ~17 px early on
    gap3's right edge.
    """
    rng = np.random.default_rng(seed)
    proj = np.full(SIZE, CONTENT, dtype=float)
    step = SIZE / FRAMES
    centers = [int(round((k + 1) * step)) for k in range(FRAMES - 1)]
    for c in centers:
        for d in range(-PLATEAU_HALF - TRANSITION, PLATEAU_HALF + TRANSITION + 1):
            x = c + d
            if not 0 <= x < SIZE:
                continue
            ad = abs(d)
            if ad <= PLATEAU_HALF:
                proj[x] = PLATEAU
            else:
                proj[x] = PLATEAU - (ad - PLATEAU_HALF) / TRANSITION * (PLATEAU - CONTENT)
        proj[c - PLATEAU_HALF:c + PLATEAU_HALF + 1] += (
            rng.uniform(-3, 3, 2 * PLATEAU_HALF + 1) / 255.0
        )
    if stain:
        c = centers[2]
        proj[c + STAIN_OFFSET:c + STAIN_OFFSET + STAIN_WIDTH] = STAIN_LEVEL
    return proj, centers


def naive_edges(proj, centers):
    boundaries = [0] + list(centers) + [SIZE]
    return gap_edges_from_boundaries(proj, boundaries, FRAMES, SIZE, mode="peak")


def interior_width_cv(edges):
    """CV of interior frame widths (first/last frames excluded: their scan-edge
    spans dominate the variance and mask single-gap displacements)."""
    bounds = [0]
    for le, re in edges:
        bounds.extend([le, re])
    bounds.append(SIZE)
    widths = [bounds[i + 1] - bounds[i] for i in range(0, len(bounds) - 1, 2)]
    interior = widths[1:-1]
    mean_w = float(np.mean(interior))
    return float(np.std(interior) / mean_w) if mean_w > 0 else float("inf")


class RefineBoundaryPairsTests(unittest.TestCase):
    @given(st.integers(1, 4000), st.sampled_from(["peak", "valley"]))
    def test_default_radius_uses_signal_length(self, size, mode):
        signal = np.linspace(0, 1, size)
        radius = max(8, min(200, int(size * 0.08)))
        self.assertEqual(
            detector._local_contrast(signal, size // 2, mode),
            detector._local_contrast(signal, size // 2, mode, radius),
        )

    @given(st.integers(1, 40), st.sampled_from([2, 3]))
    def test_reversed_gap_refines_like_ordered_gap(self, width, frames):
        tail = [(200, 200)] if frames == 3 else []
        def refine(pair):
            return _refine_boundary_pairs(
                np.zeros(frames * 100), [pair] + tail, frames, frames * 100, "peak"
            )
        self.assertEqual(refine((100, 100 - width)), refine((100 - width, 100)))

    @given(st.integers(1, 40))
    def test_invalid_partitions_cannot_win_against_point_gaps(self, width):
        for edges in ([(50, 50 - width), (90, 90)], [(50, 50 + width), (50, 90)]):
            bounds = [0, *edges[0], *edges[1], 120]
            self.assertEqual(detector.evaluate_uniformity(bounds), float("inf"))
            self.assertEqual(detector._compute_frame_width_cv(edges, 120), float("inf"))
        self.assertTrue(np.isfinite(detector.evaluate_uniformity([0, 50, 50, 120])))
        self.assertTrue(np.isfinite(detector._compute_frame_width_cv([(50, 50)], 120)))

    def _require_impl(self):
        if _refine_boundary_pairs is None:
            self.fail("_refine_boundary_pairs is not implemented in detector.py yet")

    def test_function_exists_and_improves_misplaced_edge(self):
        proj, centers = make_projection(stain=True)
        clean_proj, _ = make_projection(stain=False)
        edges = naive_edges(proj, centers)
        clean_edges = naive_edges(clean_proj, centers)

        gap3 = edges[2]
        clean_re = clean_edges[2][1]
        # Setup validation (green on legacy code): the stain drags the naive
        # right edge inward by at least 15 px.
        self.assertLessEqual(
            gap3[1], clean_re - 15,
            f"stain setup broken: naive right edge {gap3[1]} is not >=15 px "
            f"inside the clean edge {clean_re}",
        )

        self._require_impl()
        refined = _refine_boundary_pairs(proj, edges, FRAMES, SIZE, "peak")
        refined_re = refined[2][1]
        truth_re = centers[2] + PLATEAU_HALF  # physical gap boundary: plateau end
        self.assertLessEqual(
            abs(refined_re - truth_re), 8,
            f"refined right edge {refined_re} is not within 8 px of the "
            f"physical gap boundary {truth_re} (naive was {gap3[1]})",
        )
        naive_cv = interior_width_cv(edges)
        refined_cv = interior_width_cv(refined)
        self.assertLess(
            refined_cv, naive_cv,
            f"interior frame-width CV did not improve: {refined_cv:.5f} "
            f"vs naive {naive_cv:.5f}",
        )

    def test_does_not_move_clean_edges(self):
        # Sentinel: on a clean strip the joint fit must leave the naive edges
        # alone (<=2 px drift per edge).  On legacy code this fails with the
        # same "not implemented" message — expected, see module docstring.
        self._require_impl()
        proj, centers = make_projection(stain=False)
        edges = naive_edges(proj, centers)
        refined = _refine_boundary_pairs(proj, edges, FRAMES, SIZE, "peak")
        self.assertEqual(len(refined), len(edges))
        for (le, re), (rle, rre) in zip(edges, refined):
            with self.subTest(edge=(le, re)):
                self.assertLessEqual(abs(rle - le), 2)
                self.assertLessEqual(abs(rre - re), 2)


if __name__ == "__main__":
    unittest.main()
