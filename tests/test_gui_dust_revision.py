import os
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).parent))
from test_dust_app import DustWindow, QApplication, _fixture
from negativecutter_core import dust
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest


class DustRevisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp_path = Path(directory.name)

    def test_real_compare_and_invalidation(self):
        tmp_path = self.tmp_path
        path = tmp_path / "中文 扫描.tif"
        _fixture(path)
        w = DustWindow()
        try:
            w.show()
            w._load_image(str(path))
            w._on_preview()
            for _ in range(500):
                QTest.qWait(10)
                if w._spots is not None and w._repaired is not None:
                    break
            canvas = w._canvas
            original = canvas._pixmap_item.pixmap().toImage()
            marker = canvas._dust_items[0]
            w._btn_marks.click()
            assert not marker.isVisible() and not canvas._stripe_items[0].isVisible()
            canvas.scale(2, 2)
            zoom = canvas.transform()
            QTest.keyPress(canvas, Qt.Key.Key_Space)
            assert canvas._pixmap_item.pixmap().toImage() != original
            QTest.keyRelease(canvas, Qt.Key.Key_Space)
            assert canvas._pixmap_item.pixmap().toImage() == original
            assert canvas.transform() == zoom and not marker.isVisible()
            w._btn_marks.click()
            assert marker.isVisible()
            w._btn_effect.click()
            assert canvas._pixmap_item.pixmap().toImage() != original
            w._btn_effect.click()
            assert canvas._pixmap_item.pixmap().toImage() == original
            w._on_toggle_spot(0)
            assert w._repaired is None
            w._sensitivity.setCurrentIndex(0)
            QTest.qWait(150)
            assert w._repaired is None and not w._btn_export.isEnabled()
        finally:
            w.close()

    def test_export_waits_for_latest_revision(self):
        tmp_path = self.tmp_path
        path = tmp_path / "连续 修改.tif"
        _fixture(path)
        w = DustWindow()
        try:
            w._load_image(str(path))
            image = dust.imread_any(str(path))
            spots = dust.detect_spots(image, sensitivity=30)
            w._on_detected(dict(spots=spots, stripes=dust.detect_stripes(image, sensitivity=30)))
            w._on_toggle_spot(0)
            w._stripe_check.setChecked(False)
            w._on_export()
            expected = image.copy()
            dust.repair_image(expected, spots.active_mask({0}))
            actual = dust.imread_any(str(tmp_path / "连续 修改_NC除尘.tif"))
            assert (actual == expected).all()
        finally:
            w.close()

    def test_fixed_export_and_inline_retry(self):
        from PyQt6.QtWidgets import QScrollArea, QMessageBox, QPushButton

        def fail(*args, **kwargs):
            raise RuntimeError("模拟异常")

        def wait_for(predicate):
            for _ in range(300):
                QTest.qWait(10)
                if predicate():
                    return
            assert predicate()

        tmp_path = self.tmp_path
        path = tmp_path / "重试.tif"
        _fixture(path)
        w = DustWindow()
        try:
            w.show()
            w._load_image(str(path))
            self.app.processEvents()
            scroll = w.findChild(QScrollArea)
            assert not scroll.isAncestorOf(w._btn_export)
            assert scroll.verticalScrollBar().maximum() == 0
            assert w.findChildren(QPushButton, "primary") == [w._btn_export]
            warnings = []
            self.enterContext(patch.object(QMessageBox, "warning", lambda *args: warnings.append(args)))
            with patch.object(dust, "detect_spots", fail):
                w._on_preview()
                wait_for(lambda: w._worker is None)
            assert not warnings and w._btn_retry.isVisible()
            with patch.object(dust, "repair_image", fail):
                w._btn_retry.click()
                wait_for(lambda: w._btn_retry.isVisible())
            assert w._spots and not w._btn_export.isEnabled()
            w._btn_retry.click()
            wait_for(lambda: w._repaired is not None)
            assert not w._btn_retry.isVisible()
            w._btn_effect.click()
            w._sensitivity.setCurrentIndex(2)
            assert w._spots is w._repaired is w._canvas._after is None
            assert not w._btn_effect.isChecked() and not w._btn_export.isEnabled()
            assert not w._canvas._dust_items and not w._canvas._stripe_items
        finally:
            w.close()

    def test_export_does_not_block_when_repair_finished_signal_already_emitted(self):
        from PyQt6.QtCore import QObject, QTimer, pyqtSignal

        class FinishedWorker(QObject):
            finished = pyqtSignal()

            def isFinished(self):
                return True

        tmp_path = self.tmp_path
        path = tmp_path / "已完成竞态.tif"
        _fixture(path)
        w = DustWindow()
        try:
            w._image_path = str(path)
            image = dust.imread_any(str(path))
            w._original = image
            w._spots = dust.detect_spots(image, sensitivity=30)
            w._repaired = image.copy()
            worker = FinishedWorker()
            w._repair = worker
            worker.finished.connect(
                lambda: QTimer.singleShot(0, lambda: setattr(w, "_repair", None))
            )
            worker.finished.emit()
            rescued = []
            QTimer.singleShot(200, lambda: (rescued.append(True), worker.finished.emit()))
            w._on_export()
            self.assertFalse(rescued)
            self.assertTrue((tmp_path / "已完成竞态_NC除尘.tif").exists())
        finally:
            w._repair = None
            w._original = None
            w.close()

    def test_canvas_background_follows_appearance(self):
        from PyQt6.QtGui import QColor
        from shared_ui import install_theme

        w = DustWindow()
        try:
            theme = install_theme(self.app, w)
            theme.actions["light"].trigger()
            theme.sync(Qt.ColorScheme.Dark)
            assert w._canvas.backgroundBrush().color() == QColor("#eceff2")
            theme.actions["dark"].trigger()
            assert w._canvas.backgroundBrush().color() == QColor("#050708")
        finally:
            w.close()
