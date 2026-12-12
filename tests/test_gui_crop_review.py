import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "APP"))

import numpy as np
from PIL import Image
from PyQt6.QtWidgets import QApplication
from filmcrop.gui.main_window import MainWindow
from filmcrop.export import crop_and_save


class CropReview(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name) / "拍立得 测试.png"
        self.pixels = np.random.default_rng(17).integers(0, 255, (400, 320, 3), dtype=np.uint8)
        Image.fromarray(self.pixels).save(self.source)
        self.win = MainWindow()
        self.addCleanup(self.win.close)
        self.win._load_image(str(self.source))
        self.win._film_format_combo.setCurrentIndex(self.win._film_format_combo.findData("instax"))
        self.frame = dict(index=1, left=10, right=310, top=10, bottom=390,
                          corners=[[10,10],[310,10],[310,390],[10,390]],
                          photoBox=[[30,30],[290,32],[288,301],[32,300]])
        with patch("filmcrop.detector.analyze_image",return_value={"frames":[self.frame]}):
            self.win._do_detect(0)

    def test_numeric_edit_preview_and_export_share_geometry(self):
        w = self.win
        w._coord_spins["left"].setValue(50)
        frame = w._frames[0]
        self.assertEqual(min(x for x,y in frame["photoBox"]), 50)
        self.assertEqual(frame["corners"][0], [10,10])
        preview = w._preview_array(0)
        [out] = crop_and_save(str(self.source), w._frames, str(self.source.parent / "成品"), fmt="PNG")
        with Image.open(out) as image:
            np.testing.assert_array_equal(preview, np.array(image))
        w._undo()
        self.assertEqual(w._frames[0]["photoBox"][0], [30,30])

    def test_card_and_photo_are_independent(self):
        w = self.win
        w._border.setChecked(True)
        w._coord_spins["top"].setValue(20)
        w._border.setChecked(False)
        self.assertEqual(w._coord_spins["top"].value(), 30)
        w._border.setChecked(True)
        self.assertEqual(w._coord_spins["top"].value(), 20)
        w._restore_frame()
        self.assertEqual(w._frames[0]["corners"][0], [10,10])

    def test_overview_refits_when_filmstrip_appears(self):
        w = self.win
        w.resize(1000, 720)
        w.show()
        self.app.processEvents()
        w._image_view.reset_zoom()
        w.resize(900, 580)
        self.app.processEvents()
        v = w._image_view
        rect = v.mapFromScene(v.sceneRect()).boundingRect()
        self.assertTrue(v.viewport().rect().contains(rect), (v.viewport().rect(), rect))

    def test_filmstrip_overlays_without_shrinking_canvas(self):
        w = self.win
        w.resize(1000, 720)
        w.show()
        self.app.processEvents()
        canvas_before = w._image_view.viewport().rect()
        overlay = w._filmstrip_overlay
        self.assertTrue(w._frame_list.isVisible())
        self.assertEqual(overlay.parent(), w._image_view.viewport())
        w._frame_list.setVisible(True)
        self.app.processEvents()
        canvas_after = w._image_view.viewport().rect()
        self.assertEqual(canvas_before, canvas_after)
        self.assertGreater(overlay.geometry().top(), canvas_after.height() // 2)
        self.assertEqual(overlay.geometry().bottom(), canvas_after.height() - 1 - 12)
