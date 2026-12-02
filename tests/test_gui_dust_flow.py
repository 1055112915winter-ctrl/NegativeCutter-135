import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import cv2
import numpy as np


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "APP"))
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QDialog

from negativecutter_core import dust
from filmcrop.gui.image_view import DustSpotItem
from filmcrop.gui.main_window import DustDetectWorker, MainWindow
from filmcrop.gui.style_sheet import build_stylesheet


def _make_dusted(path: Path, spots=((100, 100), (300, 250))) -> None:
    y = np.linspace(90, 130, 400, dtype=np.float32)[:, None]
    x = np.linspace(0, 20, 500, dtype=np.float32)[None, :]
    img = np.dstack([y + x] * 3).astype(np.uint8)
    for sx, sy in spots:
        cv2.circle(img, (sx, sy), 3, (255, 255, 255), -1)
    cv2.imwrite(str(path), img)


class GuiDustFlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyleSheet(build_stylesheet())

    def setUp(self):
        self.window = MainWindow()
        self.window._img_w = 500
        self.window._img_h = 400
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.image_path = str(Path(self.tmp.name) / "scan.tif")
        _make_dusted(Path(self.image_path))
        self.result = dust.detect_spots(dust.imread_any(self.image_path))
        assert len(self.result.spots) == 2, "synthetic fixture must yield 2 spots"

    def tearDown(self):
        self.window.close()

    def _finish_detection(self):
        self.window._image_path = self.image_path
        self.window._on_dust_finished(self.result)

    def test_worker_emits_result_for_real_file(self):
        worker = DustDetectWorker(self.image_path, 30)
        received = []
        worker.finished_ok.connect(received.append)
        worker.run()

        self.assertEqual(len(received), 1)
        self.assertEqual(len(received[0].spots), 2)

    def test_worker_maps_cancellation_to_cancelled_signal(self):
        worker = DustDetectWorker(self.image_path, 30)
        cancelled = []
        worker.cancelled.connect(lambda: cancelled.append(True))
        with patch("negativecutter_core.dust.detect_spots",
                   side_effect=dust.DustCancelledError):
            worker.run()

        self.assertEqual(cancelled, [True])

    def test_worker_maps_unexpected_error_to_failed_signal(self):
        worker = DustDetectWorker(self.image_path, 30)
        failed = []
        worker.failed.connect(failed.append)
        with patch("negativecutter_core.dust.detect_spots",
                   side_effect=RuntimeError("boom")):
            worker.run()

        self.assertEqual(failed, ["boom"])

    def test_finished_detection_marks_canvas_and_status(self):
        self._finish_detection()

        self.assertIs(self.window._dust_result, self.result)
        self.assertEqual(len(self.window._image_view._dust_items), 2)
        self.assertEqual(self.window._dust_status.text(), "检出 2 处，排除 0 处")
        self.assertFalse(self.window._btn_dust_reset.isEnabled())
        for item in self.window._image_view._dust_items:
            self.assertIsInstance(item, DustSpotItem)

    def test_clicking_marker_toggles_exclusion(self):
        self._finish_detection()
        item = self.window._image_view._dust_items[0]

        item.mousePressEvent(MagicMock())
        self.assertEqual(self.window._dust_excluded, {0})
        self.assertTrue(item._excluded)
        self.assertEqual(self.window._dust_status.text(), "检出 2 处，排除 1 处")
        self.assertTrue(self.window._btn_dust_reset.isEnabled())

        item.mousePressEvent(MagicMock())
        self.assertEqual(self.window._dust_excluded, set())
        self.assertFalse(item._excluded)

    def test_reset_restores_all_exclusions(self):
        self._finish_detection()
        for item in self.window._image_view._dust_items:
            item.mousePressEvent(MagicMock())
        self.assertEqual(self.window._dust_excluded, {0, 1})

        self.window._on_dust_reset()
        self.assertEqual(self.window._dust_excluded, set())
        self.assertFalse(self.window._btn_dust_reset.isEnabled())
        for item in self.window._image_view._dust_items:
            self.assertFalse(item._excluded)

    def test_reset_image_state_clears_dust(self):
        self._finish_detection()
        self.window._reset_image_state()

        self.assertIsNone(self.window._dust_result)
        self.assertEqual(self.window._image_view._dust_items, [])
        self.assertEqual(self.window._dust_status.text(), "未检测")

    def test_export_dialog_receives_active_spot_count(self):
        self._finish_detection()
        self.window._frames = [{"index": 1, "top": 10, "bottom": 90,
                                "left": 20, "right": 80}]
        self.window._dust_excluded = {0}

        dialog = MagicMock()
        dialog.exec.return_value = QDialog.DialogCode.Rejected
        with patch("filmcrop.gui.main_window.ExportDialog", return_value=dialog) as cls:
            self.window._on_export_images()

        self.assertEqual(cls.call_args.kwargs["dust_count"], 1)

    def test_export_passes_mask_without_excluded_spots(self):
        self._finish_detection()
        self.window._frames = [{"index": 1, "top": 10, "bottom": 90,
                                "left": 20, "right": 80}]
        excluded_spot = self.result.spots[0]
        kept_spot = self.result.spots[1]
        self.window._dust_excluded = {0}

        dialog = MagicMock()
        dialog.exec.return_value = QDialog.DialogCode.Accepted
        dialog.options.return_value = {
            "output_dir": self.tmp.name, "format": "TIFF", "quality": 95,
            "color_space": "sRGB", "dust_remove": True,
        }
        captured = {}

        def fake_crop_and_save(*args, **kwargs):
            captured.update(kwargs)
            return [str(Path(self.tmp.name) / "out.tif")]

        with patch("filmcrop.gui.main_window.ExportDialog", return_value=dialog), \
                patch("filmcrop.export.crop_and_save", side_effect=fake_crop_and_save):
            self.window._on_export_images()

        mask = captured["dust_mask"]
        self.assertIsNotNone(mask)
        self.assertFalse(mask[excluded_spot.y, excluded_spot.x])
        self.assertTrue(mask[kept_spot.y, kept_spot.x])
        self.assertTrue(captured["is_cancelled"])

    def test_export_without_dust_remove_passes_no_mask(self):
        self._finish_detection()
        self.window._frames = [{"index": 1, "top": 10, "bottom": 90,
                                "left": 20, "right": 80}]

        dialog = MagicMock()
        dialog.exec.return_value = QDialog.DialogCode.Accepted
        dialog.options.return_value = {
            "output_dir": self.tmp.name, "format": "TIFF", "quality": 95,
            "color_space": "sRGB", "dust_remove": False,
        }
        captured = {}

        def fake_crop_and_save(*args, **kwargs):
            captured.update(kwargs)
            return ["x"]

        with patch("filmcrop.gui.main_window.ExportDialog", return_value=dialog), \
                patch("filmcrop.export.crop_and_save", side_effect=fake_crop_and_save):
            self.window._on_export_images()

        self.assertIsNone(captured["dust_mask"])

    def test_dust_source_prefers_dng_temp_tiff(self):
        self.window._image_path = "/tmp/scan.dng"
        self.assertEqual(self.window._dust_source_path(), "/tmp/scan.dng")
        self.window._dng_tmp_path = "/tmp/preview.tif"
        self.assertEqual(self.window._dust_source_path(), "/tmp/preview.tif")


if __name__ == "__main__":
    unittest.main()
