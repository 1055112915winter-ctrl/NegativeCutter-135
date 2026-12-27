import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "APP"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt, QPoint
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QGroupBox, QSlider

from filmcrop.gui.batch_dialog import BatchDialog
from filmcrop.gui.export_dialog import ExportDialog


class DialogRevisionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_export_quality(self):
        dialog = ExportDialog(image_path="/tmp/胶片 01.tif")
        self.addCleanup(dialog.close)
        dialog._format_combo.setCurrentText("JPEG")
        dialog.show()
        slider = dialog.findChild(QSlider)
        self.assertIsNotNone(slider)
        self.assertEqual(slider.minimum(), 1)
        QTest.mouseClick(slider, Qt.MouseButton.LeftButton, pos=QPoint(12, 32))
        self.assertEqual(dialog.options()["quality"], 1)
        QTest.qWait(160)
        self.assertEqual(slider.display_value, 1)
        dialog._format_combo.setCurrentText("PNG")
        self.assertFalse(slider.isVisible())
        self.assertEqual(dialog.options()["output_dir"], str(Path("/tmp") / "cropped"))

    def test_batch_groups_and_error(self):
        dialog = BatchDialog()
        self.addCleanup(dialog.close)
        groups = {g.title() for g in dialog.findChildren(QGroupBox)}
        self.assertTrue({"文件夹", "自动修复", "高级修复"} <= groups)
        slider = dialog.findChild(QSlider)
        self.assertEqual(slider.minimum(), 60)
        dialog._outfmt_combo.setCurrentIndex(1)
        dialog._set_running(True)
        dialog._set_running(False)
        self.assertTrue(slider.isHidden())
        dialog._start()
        self.assertIn("输入", dialog._status.text())
        with patch("filmcrop.gui.batch_dialog.QFileDialog.getOpenFileName",
                   return_value=("组件 包.zip", "")), patch(
                "filmcrop.gui.batch_dialog.lama_component.install_bundle",
                side_effect=ValueError("损坏")):
            dialog._on_install_lama()
        self.assertIn("损坏", dialog._lama_hint.text())
