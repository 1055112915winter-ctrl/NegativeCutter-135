"""Dust app: detection markers, exclusion, and repaired export."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT / "APP", ROOT / "src", ROOT / "DustApp"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from PyQt6.QtWidgets import QApplication

from dust_app.window import DustWindow


def _fixture(path: Path, dtype=np.uint8) -> None:
    peak = 255 if dtype == np.uint8 else 65535
    background = int(peak * 0.45)
    arr = np.full((300, 400, 3), background, dtype=dtype)
    arr[190:198, 200:208] = peak                   # bright dust spot
    arr[80:88, 80:88] = 0                          # dark dust spot
    arr[:, 320:324] = int(peak * 0.65)             # vertical stripe
    Image.fromarray(arr.astype(np.uint8) if dtype == np.uint8 else (arr // 257).astype(np.uint8)).save(path)


class DustAppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _window(self):
        window = DustWindow()
        self.addCleanup(window.close)
        return window

    def test_detection_draws_markers(self):
        from negativecutter_core import dust

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "scan.tif"
            _fixture(source)
            window = self._window()
            window._load_image(str(source))
            image = dust.imread_any(str(source))
            payload = {
                "spots": dust.detect_spots(image, sensitivity=30),
                "stripes": dust.detect_stripes(image, sensitivity=30),
            }
            window._on_detected(payload)
            self.assertGreaterEqual(len(payload["spots"].spots), 2)
            self.assertGreaterEqual(len(payload["stripes"].bands), 1)
            self.assertIn("尘点", window._status_label.text())
            self.assertTrue(window._btn_export.isEnabled())

    def test_exclusion_updates_status(self):
        from negativecutter_core import dust

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "scan.tif"
            _fixture(source)
            window = self._window()
            window._load_image(str(source))
            image = dust.imread_any(str(source))
            window._on_detected({
                "spots": dust.detect_spots(image, sensitivity=30),
                "stripes": dust.detect_stripes(image, sensitivity=30),
            })
            window._on_toggle_spot(0)
            self.assertIn("排除 1", window._status_label.text())
            window._on_reset_exclusions()
            self.assertIn("排除 0", window._status_label.text())

    def test_export_writes_repaired_copy_and_keeps_source(self):
        from negativecutter_core import dust

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "scan.tif"
            _fixture(source)
            before = source.read_bytes()
            window = self._window()
            window._load_image(str(source))
            image = dust.imread_any(str(source))
            window._on_detected({
                "spots": dust.detect_spots(image, sensitivity=30),
                "stripes": dust.detect_stripes(image, sensitivity=30),
            })
            window._on_export()

            output = Path(tmp) / "scan_NC除尘.tif"
            self.assertTrue(output.is_file())
            self.assertEqual(source.read_bytes(), before)
            repaired = dust.imread_any(str(output))
            self.assertEqual(repaired.shape, image.shape)
            background = int(image[5, 5, 0])
            self.assertLess(abs(int(repaired[194, 204, 0]) - background), 30)
            self.assertLess(abs(int(repaired[84, 84, 0]) - background), 30)


if __name__ == "__main__":
    unittest.main()
