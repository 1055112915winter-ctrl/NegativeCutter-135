import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
from PIL import Image
from PyQt6.QtWidgets import QApplication, QDialog

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(ROOT / "APP"))
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from filmcrop.gui.main_window import MainWindow
from filmcrop._vendor import tifffile
from test_fff_loading import write_test_tiff
from test_multi_strip_120 import make_strip, compose_bands


class GuiFffWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = MainWindow()
        self.tmp = tempfile.TemporaryDirectory(prefix="nc_gui_fff_")
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.window.close()
        self.tmp.cleanup()

    def _write_fff(self, rgb_u16, name="scan.fff", thumbnail_first=False):
        path = self.dir / name
        main_page = {"data": rgb_u16, "new_subfile_type": 0}
        thumb_page = {"data": (rgb_u16[::8, ::8] >> 8).astype(np.uint8), "new_subfile_type": 1}
        pages = [thumb_page, main_page] if thumbnail_first else [main_page, thumb_page]
        write_test_tiff(str(path), pages, byte_order=">")
        return path

    def test_open_dialog_filter_includes_fff(self):
        captured = {}

        def fake_open(*args, **kwargs):
            captured["filter"] = args[3] if len(args) > 3 else kwargs.get("filter", "")
            return "", ""

        with patch("filmcrop.gui.main_window.QFileDialog.getOpenFileName", side_effect=fake_open):
            self.window._on_open()
        self.assertIn("*.fff", captured.get("filter", ""))

    def test_load_image_decodes_full_res_16bit_temp_tiff(self):
        h, w = 60, 90
        rgb = np.random.default_rng(7).integers(0, 65535, size=(h, w, 3), dtype=np.uint16)
        path = self._write_fff(rgb)
        self.window._load_image(str(path))
        self.assertEqual(self.window._image_path, str(path))
        self.assertIsNotNone(self.window._dng_tmp_path, ".fff should use a decoded temp TIFF")
        arr = tifffile.imread(self.window._dng_tmp_path)
        self.assertEqual(arr.dtype, np.uint16)
        self.assertEqual(arr.shape, (h, w, 3))
        np.testing.assert_array_equal(arr, rgb)

    def test_gui_fff_multi_row_detect_and_export_16bit_tiff(self):
        bands = [make_strip("6x6", 6, seed=s) for s in (71, 72)]
        gray, _gt = compose_bands(bands, stack_axis=0, bg=235)
        # Simulate 16-bit negative RGB (orange-ish cast) at full resolution
        g16 = gray.astype(np.uint16) * 257
        rgb = np.stack([g16, (g16 * 0.85).astype(np.uint16), (g16 * 0.6).astype(np.uint16)], axis=-1)
        path = self._write_fff(rgb, name="multi_6x6.fff", thumbnail_first=True)

        self.window._load_image(str(path))
        idx = self.window._film_format_combo.findData("6x6")
        self.window._film_format_combo.setCurrentIndex(idx)

        with patch("PyQt6.QtWidgets.QMessageBox.warning") as warn:
            self.window._do_detect(0)
            self.assertFalse(warn.called, f"detect failed: {warn.call_args}")

        self.assertEqual(len(self.window._frames), 12)
        self.assertEqual(self.window._img_w, gray.shape[1])
        self.assertEqual(self.window._img_h, gray.shape[0])

        out_dir = self.dir / "out"
        out_dir.mkdir()
        dialog = MagicMock()
        dialog.exec.return_value = QDialog.DialogCode.Accepted
        dialog.options.return_value = {
            "output_dir": str(out_dir),
            "format": "tiff",
            "quality": 95,
            "color_space": "sRGB",
            "crop_target": "card",
        }
        with patch("filmcrop.gui.main_window.ExportDialog", return_value=dialog):
            self.window._on_export_images()

        files = sorted(out_dir.glob("*.tif"))
        self.assertEqual(len(files), 12)
        arr = tifffile.imread(str(files[0]))
        self.assertEqual(arr.dtype, np.uint16)
        f0 = self.window._frames[0]
        self.assertEqual(arr.shape[1], f0["right"] - f0["left"])
        self.assertEqual(arr.shape[0], f0["bottom"] - f0["top"])


if __name__ == "__main__":
    unittest.main()
