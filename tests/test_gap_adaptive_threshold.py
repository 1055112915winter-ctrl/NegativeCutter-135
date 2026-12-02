"""P0-1 contract tests: adaptive drop_frac / min_range in gap_edges_from_boundaries.

Target behavior (not yet implemented):
  drop_frac is chosen per gap from the local plateau-to-content range_:
    range_ >= 0.30        -> drop_frac 0.10 (walk further into the transition)
    0.12 <= range_ < 0.30 -> drop_frac 0.15 (unchanged)
    range_ < 0.12         -> drop_frac 0.22 (bail out earlier on mushy gaps)
  min_range floor lowered 0.10 -> 0.06 (below the floor the soft_floor
  symmetric fallback still applies).
"""

import sys
import unittest
from pathlib import Path

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from negativecutter_core.detector import gap_edges_from_boundaries


SIZE = 6000
FRAMES = 6
PLATEAU_HALF = 30
TRANSITION = 40


def make_projection(plateau, content, size=SIZE, frames=FRAMES,
                    plateau_half=PLATEAU_HALF, transition=TRANSITION):
    """Flat frame content with bright gap plateaus and linear transitions."""
    proj = np.full(size, content, dtype=float)
    step = size / frames
    centers = [int(round((k + 1) * step)) for k in range(frames - 1)]
    for c in centers:
        for d in range(-plateau_half - transition, plateau_half + transition + 1):
            x = c + d
            if not 0 <= x < size:
                continue
            ad = abs(d)
            if ad <= plateau_half:
                proj[x] = plateau
            else:
                t = (ad - plateau_half) / transition
                proj[x] = plateau - t * (plateau - content)
    return proj, centers


def soft_floor(size=SIZE, frames=FRAMES):
    pstep = size / frames
    return max(2 * max(2, int(pstep * 0.002)), int(pstep * 0.004))


class GapAdaptiveThresholdTests(unittest.TestCase):
    def _edges(self, proj, centers, size=SIZE, frames=FRAMES):
        boundaries = [0] + list(centers) + [size]
        return gap_edges_from_boundaries(
            proj, boundaries, frames, size, mode="peak"
        )

    def test_low_contrast_gap_walks_further(self):
        # range_ = 0.60 - 0.45 = 0.15 with a 40 px linear transition.
        # Old fixed drop_frac=0.15 places the edge at the first sample below
        # plateau - 0.15*range; the adaptive low-contrast band must walk at
        # least to where the signal crosses plateau - 0.20*range.
        plateau, content = 0.60, 0.45
        proj, centers = make_projection(plateau, content)
        range_ = plateau - content
        edges = self._edges(proj, centers)
        self.assertEqual(len(edges), FRAMES - 1)
        for (le, re), c in zip(edges, centers):
            crossing = None
            for x in range(c, len(proj)):
                if proj[x] <= plateau - 0.20 * range_:
                    crossing = x
                    break
            self.assertIsNotNone(crossing)
            with self.subTest(center=c):
                self.assertGreaterEqual(
                    re,
                    crossing,
                    f"right half-width {re - c} stops before the "
                    f"plateau-0.20*range crossing at {crossing - c}",
                )

    def test_mid_contrast_unchanged(self):
        # Sentinel: range_ = 0.20 sits in the middle band where drop_frac
        # stays 0.15, so edges must match the legacy fixed-0.15 positions.
        plateau, content = 0.65, 0.45
        proj, centers = make_projection(plateau, content)
        range_ = plateau - content
        threshold = plateau - 0.15 * range_
        # First distance beyond the plateau where the ramp leaves the band.
        d_out = PLATEAU_HALF + 1
        while plateau - (d_out - PLATEAU_HALF) / TRANSITION * range_ >= threshold:
            d_out += 1
        edges = self._edges(proj, centers)
        self.assertEqual(len(edges), FRAMES - 1)
        for (le, re), c in zip(edges, centers):
            with self.subTest(center=c):
                self.assertEqual((le, re), (c - d_out + 1, c + d_out))

    def test_range_floor_lowered(self):
        # range_ = 0.08: below the legacy min_range=0.10 the old code gives
        # up and emits a 2*soft_floor sliver.  With the floor lowered to 0.06
        # the plateau walk must run and find the real (much wider) gap.
        plateau, content = 0.52, 0.44
        proj, centers = make_projection(plateau, content)
        edges = self._edges(proj, centers)
        self.assertEqual(len(edges), FRAMES - 1)
        floor = soft_floor()
        for (le, re), c in zip(edges, centers):
            with self.subTest(center=c):
                self.assertGreater(
                    re - le,
                    4 * floor,
                    f"gap width {re - le} collapsed to the soft_floor "
                    f"fallback (soft_floor={floor})",
                )


if __name__ == "__main__":
    unittest.main()
