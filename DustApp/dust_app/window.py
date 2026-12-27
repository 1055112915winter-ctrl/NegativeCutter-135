"""NegativeCutter Dust main window: preview spots and stripes, export a repaired TIFF."""

from __future__ import annotations

import sys
from pathlib import Path

from PyQt6.QtCore import Qt, QEvent, QEventLoop, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QPixmap, QKeySequence
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from dust_app import __version__
from dust_app.canvas import DustCanvas
from shared_ui.logo import create_app_icon
from shared_ui import install_theme


class DustWorker(QThread):
    """Detect stripes then spots off the GUI thread."""

    progress = pyqtSignal(int)
    finished_ok = pyqtSignal(object)
    failed = pyqtSignal(str)
    cancelled = pyqtSignal()

    def __init__(self, image, sensitivity: int, parent=None):
        super().__init__(parent)
        self._image = image
        self._sensitivity = sensitivity

    def run(self):
        from negativecutter_core import dust

        try:
            image = self._image
            stripes = dust.detect_stripes(
                image,
                sensitivity=self._sensitivity,
                on_progress=lambda f: self.progress.emit(int(f * 45)),
                is_cancelled=self.isInterruptionRequested,
            )
            spots = dust.detect_spots(
                image,
                sensitivity=self._sensitivity,
                on_progress=lambda f: self.progress.emit(45 + int(f * 55)),
                is_cancelled=self.isInterruptionRequested,
            )
            self.finished_ok.emit({"spots": spots, "stripes": stripes})
        except dust.DustCancelledError:
            self.cancelled.emit()
        except Exception as exc:  # surfaced verbatim to the user
            self.failed.emit(str(exc))


class RepairWorker(QThread):
    def __init__(self, window):
        super().__init__(window)
        self.revision = window._revision
        self.source = window._original
        self.spots = window._spots if window._dust_check.isChecked() else None
        self.excluded = set(window._excluded)
        self.stripes = window._stripes if window._stripe_check.isChecked() else None
        self.lines = window._lama_check.isChecked()
        self.result = self.error = None

    def run(self):
        from negativecutter_core import dust

        try:
            image = self.source.copy()
            if self.stripes and self.stripes.mask.any():
                image = dust.repair_stripes(image, self.stripes.mask,
                                            is_cancelled=self.isInterruptionRequested)
            if self.spots and not self.isInterruptionRequested():
                dust.repair_image(image, self.spots.active_mask(self.excluded),
                                  is_cancelled=self.isInterruptionRequested)
            if self.lines and not self.isInterruptionRequested():
                from negativecutter_core import lama_component, tilted_stripes

                tracks = tilted_stripes.detect_tilted_stripes(
                    image, min_dev=4.5, min_span_ratio=0.15)
                if tracks:
                    image, _ = lama_component.repair_lines(image, tracks)
            self.result = image
        except Exception as exc:
            self.error = str(exc)


class DustWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"NegativeCutter Dust v{__version__}")
        self.setMinimumSize(1100, 760)
        self.setWindowIcon(create_app_icon())

        self._image_path: str | None = None
        self._spots = None
        self._stripes = None
        self._excluded: set = set()
        self._worker: DustWorker | None = None
        self._progress: QProgressDialog | None = None

        self._revision = 0
        self._repair = self._repaired = self._original = None
        self._holding = False
        self._build_ui()
        QApplication.instance().installEventFilter(self)
        self._build_shortcuts()
        self._refresh_lama_ui()

    # ------------------------------------------------------------------ #
    # UI
    # ------------------------------------------------------------------ #

    @staticmethod
    def _section_title(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("heading")
        return label

    def _build_ui(self) -> None:
        central = QWidget()
        root = QHBoxLayout(central)
        root.setContentsMargins(16, 16, 16, 0)
        root.setSpacing(16)

        self._canvas = DustCanvas()
        stage = QVBoxLayout()
        stage.setSpacing(8)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self._btn_marks = QPushButton("隐藏标记")
        self._btn_marks.setCheckable(True)
        self._btn_marks.toggled.connect(self._update_view)
        self._btn_effect = QPushButton("修复效果")
        self._btn_effect.setToolTip("按住空格查看修复效果")
        self._btn_effect.setEnabled(False)
        self._btn_effect.setCheckable(True)
        self._btn_effect.toggled.connect(self._update_view)
        bar.addWidget(self._btn_marks)
        bar.addWidget(self._btn_effect)
        bar.addStretch()
        self._mode = QLabel("未打开照片")
        bar.addWidget(self._mode)
        stage.addLayout(bar)
        stage.addWidget(self._canvas, 1)
        root.addLayout(stage, 1)

        side = QVBoxLayout()
        side.setSpacing(8)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self._btn_open = QPushButton("打开扫描图")
        self._btn_open.clicked.connect(self._on_open)
        self._btn_export = QPushButton("导出修复 TIFF")
        self._btn_export.setObjectName("primary")
        self._btn_export.setToolTip("保存至原图所在文件夹，文件名追加 _NC除尘")
        self._btn_export.setEnabled(False)
        self._btn_export.clicked.connect(self._on_export)
        for button in (self._btn_open, self._btn_export):
            button.setMinimumHeight(40)
            actions.addWidget(button, 1)
        side.addLayout(actions)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFixedWidth(336)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        panel = QWidget()
        settings = QVBoxLayout(panel)
        settings.setContentsMargins(8, 8, 8, 8)
        settings.setSpacing(8)
        self._file_label = QLabel("未打开文件")
        self._file_label.setWordWrap(True)
        settings.addWidget(self._file_label)
        settings.addSpacing(8)
        settings.addWidget(self._section_title("检测"))

        def setting(name, control):
            row = QHBoxLayout()
            row.setSpacing(8)
            label = QLabel(name)
            label.setBuddy(control)
            control.setAccessibleName(name)
            control.setMinimumHeight(32)
            row.addWidget(label)
            row.addStretch()
            row.addWidget(control)
            settings.addLayout(row)

        self._sensitivity = QComboBox()
        self._sensitivity.setFixedWidth(144)
        self._sensitivity.addItem("保守", 15)
        self._sensitivity.addItem("标准", 30)
        self._sensitivity.addItem("强力", 45)
        self._sensitivity.setCurrentIndex(1)
        self._sensitivity.currentIndexChanged.connect(self._clear_detection)
        setting("灵敏度", self._sensitivity)
        self._dust_check = QCheckBox()
        self._stripe_check = QCheckBox()
        for name, check in (("尘点", self._dust_check), ("竖条纹", self._stripe_check)):
            check.setChecked(True)
            check.toggled.connect(self._schedule)
            setting(name, check)

        self._btn_preview = QPushButton("开始检测")
        self._btn_preview.setEnabled(False)
        self._btn_preview.clicked.connect(self._on_preview)
        self._btn_reset = QPushButton("重置排除")
        self._btn_reset.setEnabled(False)
        self._btn_reset.clicked.connect(self._on_reset_exclusions)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addWidget(self._btn_preview)
        buttons.addWidget(self._btn_reset)
        settings.addLayout(buttons)
        self._status_label = QLabel("未检测")
        self._status_label.setWordWrap(True)
        settings.addWidget(self._status_label)
        self._btn_retry = QPushButton("重试")
        self._btn_retry.clicked.connect(self._retry)
        self._btn_retry.hide()
        settings.addWidget(self._btn_retry)
        settings.addSpacing(16)
        settings.addWidget(self._section_title("修复"))
        self._lama_check = QCheckBox()
        self._lama_check.toggled.connect(self._schedule)
        setting("细线修补", self._lama_check)
        self._btn_lama_install = QPushButton()
        self._btn_lama_install.clicked.connect(self._on_install_lama)
        settings.addWidget(self._btn_lama_install)
        settings.addStretch(1)
        scroll.setWidget(panel)
        side.addWidget(scroll, 1)
        root.addLayout(side)
        self.setCentralWidget(central)
        self._status = self.statusBar()

    def _retry(self):
        if self._spots is None:
            self._on_preview()
        else:
            self._schedule()

    def _show_failure(self, title, message):
        self._status_label.setTextFormat(Qt.TextFormat.PlainText)
        self._status_label.setText(f"{title}：{message}")
        self._btn_retry.show()
        self._btn_export.setEnabled(False)
        self._status.clearMessage()

    def _build_shortcuts(self) -> None:
        open_action = QAction(self)
        open_action.setShortcut(QKeySequence.StandardKey.Open)
        open_action.triggered.connect(self._on_open)
        self.addAction(open_action)

    # ------------------------------------------------------------------ #
    # Image
    # ------------------------------------------------------------------ #

    def _on_open(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "打开扫描图像", "",
            "Images (*.tif *.tiff *.jpg *.jpeg *.png);;All Files (*)",
        )
        if path:
            self._load_image(path)

    def _load_image(self, path: str) -> None:
        from negativecutter_core import dust

        try:
            image = dust.imread_any(path)
        except Exception as exc:
            QMessageBox.warning(self, "无法打开图像", str(exc))
            return
        self._image_path = path
        self._original = image
        self._canvas.set_image(image)
        self._clear_detection()
        height, width = image.shape[:2]
        depth = image.dtype.itemsize * 8
        self._file_label.setText(f"{Path(path).name}\n{width}×{height}  {depth}bit")
        self._btn_preview.setEnabled(True)
        self._status.showMessage(f"{Path(path).name}  {width}×{height}  {depth}bit")

    # ------------------------------------------------------------------ #
    # Detection
    # ------------------------------------------------------------------ #

    def _on_preview(self) -> None:
        if self._image_path is None or self._worker is not None:
            return
        self._clear_detection()
        self._btn_preview.setEnabled(False)
        progress = QProgressDialog("正在检测尘点和竖条纹...", "取消", 0, 100, self)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.setValue(0)
        progress.show()
        self._progress = progress
        worker = DustWorker(self._original, self._sensitivity.currentData(), self)
        worker.revision = self._revision
        self._worker = worker
        worker.progress.connect(progress.setValue)
        worker.finished_ok.connect(self._on_detected)
        worker.failed.connect(self._on_detect_failed)
        worker.cancelled.connect(self._on_detect_cancelled)
        progress.canceled.connect(worker.requestInterruption)
        worker.start()

    def _refresh_lama_ui(self) -> None:
        from negativecutter_core import lama_component

        installed = lama_component.is_installed()
        self._lama_check.setEnabled(installed)
        if not installed:
            self._lama_check.setChecked(False)
        if sys.platform != "darwin":
            self._btn_lama_install.setEnabled(False)
            self._btn_lama_install.setToolTip("LaMa 组件当前仅提供 macOS 版本，细线使用基础修复")
        self._btn_lama_install.setText(
            "重新安装 LaMa 组件…" if installed else "安装 LaMa 组件…")

    def _on_install_lama(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 LaMa 组件包", "", "ZIP (*.zip);;All Files (*)")
        if not path:
            return
        from negativecutter_core import lama_component

        try:
            lama_component.install_bundle(path)
        except Exception as exc:
            QMessageBox.warning(self, "安装失败", str(exc))
            return
        self._refresh_lama_ui()
        if self._lama_check.isChecked():
            self._schedule()
        self._status.showMessage("LaMa 组件已安装")

    def _cleanup_worker(self) -> None:
        if self._worker is not None:
            self._worker.wait()
            self._worker.deleteLater()
        self._worker = None
        if self._progress is not None:
            self._progress.close()
            self._progress = None
        self._btn_preview.setEnabled(self._image_path is not None)

    def _on_detected(self, payload) -> None:
        if self._worker and (self._worker.revision != self._revision
                             or self._progress.wasCanceled()):
            self._cleanup_worker()
            return
        self._cleanup_worker()
        self._spots = payload["spots"]
        self._stripes = payload["stripes"]
        self._excluded = set()
        self._canvas.set_dust_spots(self._spots.spots, on_toggle=self._on_toggle_spot)
        self._canvas.set_stripe_bands(self._stripes.bands)
        self._schedule()

    def _on_detect_failed(self, message: str) -> None:
        if self._worker and (self._worker.revision != self._revision
                             or self._progress.wasCanceled()):
            self._cleanup_worker()
            return
        self._cleanup_worker()
        self._clear_detection()
        self._show_failure("检测失败", message)

    def _on_detect_cancelled(self) -> None:
        self._cleanup_worker()
        self._status.showMessage("缺陷检测已取消")

    def _on_toggle_spot(self, index: int) -> None:
        if self._spots is None:
            return
        if index in self._excluded:
            self._excluded.discard(index)
        else:
            self._excluded.add(index)
        self._canvas.set_spot_excluded(index, index in self._excluded)
        self._schedule()

    def _on_reset_exclusions(self) -> None:
        if self._spots is None:
            return
        for index in sorted(self._excluded):
            self._canvas.set_spot_excluded(index, False)
        self._excluded = set()
        self._schedule()

    def _refresh_status(self) -> None:
        if self._spots is None:
            self._status_label.setText("未检测")
            self._btn_reset.setEnabled(False)
            return
        stripe_count = len(self._stripes.bands) if self._stripes is not None else 0
        self._status_label.setText(
            f"尘点 {len(self._spots.spots)} 处（排除 {len(self._excluded)}）"
            f" · 条纹 {stripe_count} 条"
        )
        self._btn_reset.setEnabled(bool(self._excluded))

    def _clear_detection(self) -> None:
        self._status.clearMessage()
        self._spots = None
        self._stripes = None
        self._excluded = set()
        self._schedule()
        self._canvas.clear_dust_spots()
        self._canvas.clear_stripe_bands()
        self._status_label.setText("未检测")
        self._btn_reset.setEnabled(False)
        self._btn_export.setEnabled(False)

    # ------------------------------------------------------------------ #
    # Export
    # ------------------------------------------------------------------ #

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.WindowDeactivate and obj is self:
            self._hold(False)
        if (event.type() in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease)
                and event.key() == Qt.Key.Key_Space
                and isinstance(obj, QWidget) and obj.window() is self
                and (self._holding or self._repaired is not None)):
            if not event.isAutoRepeat():
                self._hold(event.type() == QEvent.Type.KeyPress)
            return True
        return super().eventFilter(obj, event)

    def _hold(self, active):
        self._holding = active and self._repaired is not None
        self._update_view()

    def _update_view(self):
        hidden = self._btn_marks.isChecked()
        self._btn_marks.setText("显示标记" if hidden else "隐藏标记")
        if self._original is not None:
            after = self._holding != self._btn_effect.isChecked()
            self._canvas.show_layers(after, not hidden)
            if self._repaired is not None or self._spots is None:
                self._mode.setText("修复效果" if after else "原图")

    def _schedule(self):
        self._btn_retry.hide()
        self._btn_preview.setText("重新检测" if self._spots else "开始检测")
        self._revision += 1
        self._repaired = None
        self._btn_effect.setChecked(False)
        self._hold(False)
        self._canvas._after = None
        self._btn_effect.setEnabled(False)
        self._btn_export.setEnabled(self._spots is not None)
        self._refresh_status()
        if self._repair:
            self._repair.requestInterruption()
        elif self._spots is not None:
            self._start_repair()

    def _start_repair(self):
        self._mode.setText("正在生成修复预览…")
        self._repair = RepairWorker(self)
        self._repair.finished.connect(self._accept_repair)
        self._repair.start()

    def _accept_repair(self):
        worker = self._repair
        self._repair = None
        worker.deleteLater()
        if worker.revision != self._revision:
            if self._spots is not None:
                self._start_repair()
            return
        if worker.error is not None:
            self._mode.setText("原图")
            self._show_failure("修复失败", worker.error)
            return
        self._repaired = worker.result
        self._canvas._after = QPixmap.fromImage(self._canvas.display_image(worker.result))
        self._btn_effect.setEnabled(True)
        self._btn_export.setEnabled(True)
        self._update_view()

    def closeEvent(self, event):
        self._clear_detection()
        for worker in (self._worker, self._repair):
            if worker:
                worker.requestInterruption()
                worker.wait()
        super().closeEvent(event)

    def _on_export(self) -> None:
        from negativecutter_core import dust

        if self._image_path is None or self._spots is None:
            return
        source = Path(self._image_path)
        output = source.with_name(f"{source.stem}_NC除尘.tif")
        suffix = 1
        while output.exists():
            suffix += 1
            output = source.with_name(f"{source.stem}_NC除尘_{suffix}.tif")

        revision = self._revision
        while self._repair and revision == self._revision:
            worker = self._repair
            loop = QEventLoop()
            worker.finished.connect(loop.quit)
            if worker.isFinished():
                QTimer.singleShot(0, loop.quit)
            self._btn_export.setEnabled(False)
            loop.exec()
        if revision != self._revision or self._repaired is None:
            return
        try:
            image = self._repaired
            dust.write_image(str(output), image)
        except dust.DustCancelledError:
            self._status.showMessage("修复已取消，未写出文件")
            return
        except Exception as exc:
            from negativecutter_core.errors import classify

            code = "UNEXPECTED"
            QMessageBox.warning(
                self, "导出失败",
                f"{exc}\n\n建议: {classify(code).hint}",
            )
            self._status.showMessage(f"导出失败: {exc}")
            return


        self._status.showMessage(f"已导出修复 TIFF: {output}")


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("NegativeCutter Dust")
    app.setApplicationDisplayName("NegativeCutter Dust")
    window = DustWindow()
    install_theme(app, window)
    window.show()
    if len(sys.argv) > 1:
        from pathlib import Path

        candidate = Path(sys.argv[1])
        if candidate.is_file():
            window._load_image(str(candidate))
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
