"""P0-5 contract tests: dead-code cleanup in the detector.

Source-level assertions (red until the cleanup lands):
  * the duplicated smooth_bright computation in _detect_120_gaps collapses
    to a single occurrence;
  * the duplicated smooth_fine computation collapses to a single occurrence;
  * the no-op refine_boundaries helper is removed (definition and calls).

Behavioural sentinel (green before and after): _analyze_single_config keeps
returning a 4-tuple with monotonic, well-formed gap edges on a clean
synthetic projection.
"""

import sys
import unittest
from pathlib import Path

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import negativecutter_core.detector as detector_module
from negativecutter_core.detector import _analyze_single_config


DETECTOR_SOURCE = Path(detector_module.__file__).read_text(encoding="utf-8")


class DetectorDeadCodeTests(unittest.TestCase):
    def test_smooth_bright_computed_once(self):
        self.assertEqual(
            DETECTOR_SOURCE.count("smooth_bright = np.convolve"),
            1,
            "smooth_bright is still computed twice in _detect_120_gaps",
        )

    def test_smooth_fine_computed_once(self):
        self.assertEqual(
            DETECTOR_SOURCE.count("smooth_fine = np.convolve"),
            1,
            "smooth_fine is still computed twice in _detect_120_gaps",
        )

    def test_refine_boundaries_definition_removed(self):
        self.assertNotIn("def refine_boundaries", DETECTOR_SOURCE)

    def test_refine_boundaries_calls_removed(self):
        self.assertNotIn("refine_boundaries(", DETECTOR_SOURCE)


class AnalyzeSingleConfigSentinelTests(unittest.TestCase):
    def test_single_config_contract_unchanged(self):
        size = 6000
        rng = np.random.default_rng(5)
        proj = 0.45 + rng.uniform(-0.02, 0.02, size)
        for k in range(1, 6):
            c = int(round(k * size / 6))
            proj[c - 30:c + 30] = 0.90
        result = _analyze_single_config(proj, size, 6, 0.5)
        self.assertIsInstance(result, tuple)
        self.assertEqual(len(result), 4)
        valley_edges, valley_var, peak_edges, peak_var = result
        for edges in (valley_edges, peak_edges):
            self.assertEqual(len(edges), 5)
            prev_re = -1
            for le, re in edges:
                self.assertLessEqual(le, re)
                self.assertGreater(le, prev_re)
                prev_re = re
        self.assertTrue(np.isfinite(valley_var))
        self.assertTrue(np.isfinite(peak_var))


if __name__ == "__main__":
    unittest.main()
