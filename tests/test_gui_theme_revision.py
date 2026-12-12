import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QSettings, Qt, QEvent
from PyQt6.QtWidgets import QApplication, QMainWindow, QPushButton


class GuiThemeRevisionTest(unittest.TestCase):
    def setUp(self):
        self.tmp_path = Path(self.enterContext(TemporaryDirectory()))

    def test_appearance(self):
        import shared_ui
        app = QApplication.instance() or QApplication([])
        settings = QSettings(str(self.tmp_path / "外观.ini"), QSettings.Format.IniFormat)
        window = QMainWindow()
        button = QPushButton("导出", window)
        button.setObjectName("primary")
        original = app.styleSheet()
        try:
            theme = shared_ui.install_theme(app, window, settings=settings)
            assert theme.mode == "system"
            theme.sync(Qt.ColorScheme.Dark)
            assert "#191a1c" in app.styleSheet()
            theme.actions["light"].trigger()
            theme.sync(Qt.ColorScheme.Dark)
            assert "#e2e4e7" in app.styleSheet()
            assert "#eceff2" in app.styleSheet()
            assert "#050708" not in app.styleSheet()
            theme.actions["dark"].trigger()
            assert "#050708" in app.styleSheet()
            assert "#eceff2" not in app.styleSheet()
            theme.actions["light"].trigger()
            assert "#eceff2" in app.styleSheet()
            assert "#050708" not in app.styleSheet()
            assert shared_ui.install_theme(app, window) is theme
            window.show()
            app.processEvents()
            assert button.sizeHint().height() >= 48
            self.enterContext(patch.object(theme, "system_reduced", return_value=False))
            app.sendEvent(button, QEvent(QEvent.Type.Leave))
            assert theme.animations[button].duration() == 120
            theme.reduce_action.trigger()
            assert not theme.animations
            other = QMainWindow()
            restored = shared_ui.install_theme(app, other, settings=settings)
            assert restored.mode == "light" and restored.reduced
            other.deleteLater()
        finally:
            window.close()
            window.deleteLater()
            app.setStyleSheet(original)

    def test_control_motion(self):
        from PyQt6.QtWidgets import QCheckBox, QToolButton, QDialog, QVBoxLayout, QWidget
        from PyQt6.QtTest import QTest
        from PyQt6.QtCore import QPoint
        from shared_ui import install_theme

        app = QApplication.instance() or QApplication([])
        original = app.styleSheet()
        window = QMainWindow()
        central = QWidget()
        window.setCentralWidget(central)
        layout = QVBoxLayout(central)
        button, switch, tick, tool = QPushButton("按压"), QCheckBox("开关"), QCheckBox("勾选"), QToolButton()
        button.setObjectName("primary")
        tick.setProperty("tick", True)
        for control in (button, switch, tick, tool):
            layout.addWidget(control)
        dialog = QDialog(window)
        child = QPushButton("确认", dialog)
        settings = QSettings(str(self.tmp_path / "motion.ini"), QSettings.Format.IniFormat)
        try:
            theme = install_theme(app, window, settings=settings)
            self.enterContext(patch.object(theme, "system_reduced", return_value=False))
            window.show()
            dialog.show()
            app.processEvents()
            image = button.grab().toImage()
            assert image.height() == 48
            assert image.pixelColor(24, 3) != image.pixelColor(24, 12)
            left = Qt.MouseButton.LeftButton
            clicks = []
            button.clicked.connect(clicks.append)
            QTest.mousePress(button, left, pos=QPoint(12, 3))
            motion = theme.effects[button]
            motion.setCurrentTime(80)
            assert motion.currentValue() == 0.96
            assert theme.waves[button].origin == QPoint(12, 3)
            assert not button.grab().isNull()
            QTest.mouseRelease(button, left, pos=QPoint(12, 3))
            assert clicks == [False]
            rebound = theme.effects[button]
            assert rebound.duration() == 288
            rebound.setCurrentTime(130)
            assert rebound.currentValue() > 1
            for check in (switch, tick):
                assert check.height() == 48
                QTest.mouseClick(check, left, pos=QPoint(20, 3))
                assert check.isChecked()
                anim = theme.effects[check]
                anim.setCurrentTime(60)
                assert 0 < anim.currentValue() < 1
                assert not check.grab().isNull()
            for excluded in (tool, child):
                QTest.mouseClick(excluded, left)
                assert excluded not in theme.effects and excluded not in theme.waves
            theme.reduce_action.trigger()
            QTest.mouseClick(button, left)
            switch.toggle()
            assert not theme.effects and not theme.waves
            assert clicks == [False, False] and not switch.isChecked()
        finally:
            dialog.close()
            window.close()
            window.deleteLater()
            app.setStyleSheet(original)
