"""NegativeCutter Dust main window: preview spots and stripes, export a repaired TIFF."""

from __future__ import annotations

import sys
from pathlib import Path

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QAction, QKeySequence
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
from shared_ui.style_sheet import build_stylesheet


class DustWorker(QThread):
    """Detect stripes then spots off the GUI thread."""

    progress = pyqtSignal(int)
    finished_ok = pyqtSignal(object)
    failed = pyqtSignal(str)
    cancelled = pyqtSignal()

    def __init__(self, image_path: str, sensitivity: int, parent=None):
        super().__init__(parent)
        self._image_path = image_path
        self._sensitivity = sensitivity

    def run(self):
        from negativecutter_core import dust

        try:
            image = dust.imread_any(self._image_path)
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

        self._build_ui()
        self._build_shortcuts()
        self._refresh_lama_ui()

    # ------------------------------------------------------------------ #
    # UI
    # ------------------------------------------------------------------ #

    @staticmethod
    def _make_card() -> QWidget:
        card = QWidget()
        card.setObjectName("card")
        return card

    @staticmethod
    def _section_title(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("heading")
        return label

    def _build_ui(self) -> None:
        central = QWidget()
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._canvas = DustCanvas()
        root.addWidget(self._canvas, 1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFixedWidth(360)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        panel = QWidget()
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(16, 20, 16, 20)
        panel_layout.setSpacing(14)

        brand = QLabel("NEGATIVE CUTTER")
        brand.setObjectName("brand")
        sub = QLabel("DUST & STRIPE REPAIR")
        sub.setObjectName("subheading")
        panel_layout.addWidget(brand)
        panel_layout.addWidget(sub)

        card_scan = self._make_card()
        cs = QVBoxLayout(card_scan)
        cs.setContentsMargins(15, 14, 15, 15)
        cs.setSpacing(10)
        cs.addWidget(self._section_title("SCAN"))
        self._btn_open = QPushButton("打开扫描图")
        self._btn_open.setObjectName("primary")
        self._btn_open.setMinimumHeight(40)
        self._btn_open.clicked.connect(self._on_open)
        cs.addWidget(self._btn_open)
        self._file_label = QLabel("未打开文件")
        self._file_label.setWordWrap(True)
        cs.addWidget(self._file_label)
        panel_layout.addWidget(card_scan)

        card_dust = self._make_card()
        cd = QVBoxLayout(card_dust)
        cd.setContentsMargins(15, 14, 15, 15)
        cd.setSpacing(10)
        cd.addWidget(self._section_title("DUST"))
        cd.addWidget(QLabel("除尘灵敏度"))
        self._sensitivity = QComboBox()
        self._sensitivity.setMinimumHeight(40)
        self._sensitivity.addItem("保守", 15)
        self._sensitivity.addItem("标准", 30)
        self._sensitivity.addItem("强力", 45)
        self._sensitivity.setCurrentIndex(1)
        cd.addWidget(self._sensitivity)

        self._btn_preview = QPushButton("尘点/条纹预览")
        self._btn_preview.setEnabled(False)
        self._btn_preview.clicked.connect(self._on_preview)
        cd.addWidget(self._btn_preview)

        self._btn_reset = QPushButton("重置排除")
        self._btn_reset.setEnabled(False)
        self._btn_reset.clicked.connect(self._on_reset_exclusions)
        cd.addWidget(self._btn_reset)

        self._status_label = QLabel("未检测")
        self._status_label.setWordWrap(True)
        cd.addWidget(self._status_label)
        panel_layout.addWidget(card_dust)

        card_lines = self._make_card()
        cl = QVBoxLayout(card_lines)
        cl.setContentsMargins(15, 14, 15, 15)
        cl.setSpacing(10)
        cl.addWidget(self._section_title("LINES"))
        self._lama_check = QCheckBox("细线修补（LaMa 组件）")
        self._lama_check.setMinimumHeight(32)
        cl.addWidget(self._lama_check)
        self._btn_lama_install = QPushButton("安装 LaMa 组件…")
        self._btn_lama_install.clicked.connect(self._on_install_lama)
        cl.addWidget(self._btn_lama_install)
        self._lama_status = QLabel("")
        self._lama_status.setWordWrap(True)
        cl.addWidget(self._lama_status)
        panel_layout.addWidget(card_lines)

        card_output = self._make_card()
        co = QVBoxLayout(card_output)
        co.setContentsMargins(15, 14, 15, 15)
        co.setSpacing(10)
        co.addWidget(self._section_title("OUTPUT"))
        self._btn_export = QPushButton("导出修复 TIFF")
        self._btn_export.setEnabled(False)
        self._btn_export.clicked.connect(self._on_export)
        co.addWidget(self._btn_export)
        hint = QLabel("输出为原图旁的 _NC除尘.tif，源文件不会被覆盖。")
        hint.setWordWrap(True)
        co.addWidget(hint)
        panel_layout.addWidget(card_output)

        panel_layout.addStretch(1)
        scroll.setWidget(panel)
        root.addWidget(scroll)
        self.setCentralWidget(central)

        self._status = self.statusBar()
        self._status.showMessage(f"NegativeCutter Dust v{__version__} — 就绪，请打开扫描图像文件")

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
        self._clear_detection()
        self._canvas.set_image(image)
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
        self._btn_preview.setEnabled(False)
        progress = QProgressDialog("正在检测尘点和竖条纹...", "取消", 0, 100, self)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.setValue(0)
        progress.show()
        self._progress = progress
        worker = DustWorker(self._image_path, self._sensitivity.currentData(), self)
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
        self._btn_lama_install.setText(
            "重新安装 LaMa 组件…" if installed else "安装 LaMa 组件…")
        self._lama_status.setText(
            "组件已安装" if installed else "未安装（需单独下载组件包）")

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
        self._status.showMessage("LaMa 组件已安装")

    def _cleanup_worker(self) -> None:
        if self._worker is not None:
            self._worker.wait(10000)
        self._worker = None
        if self._progress is not None:
            self._progress.close()
            self._progress = None
        self._btn_preview.setEnabled(self._image_path is not None)

    def _on_detected(self, payload) -> None:
        self._cleanup_worker()
        self._spots = payload["spots"]
        self._stripes = payload["stripes"]
        self._excluded = set()
        self._canvas.set_dust_spots(self._spots.spots, on_toggle=self._on_toggle_spot)
        self._canvas.set_stripe_bands(self._stripes.bands)
        self._refresh_status()
        self._btn_export.setEnabled(True)
        self._status.showMessage(
            f"缺陷检测完成：尘点 {len(self._spots.spots)} 处，竖条纹 {len(self._stripes.bands)} 条"
        )

    def _on_detect_failed(self, message: str) -> None:
        self._cleanup_worker()
        self._clear_detection()
        self._status.showMessage(f"缺陷检测失败: {message}")
        QMessageBox.warning(self, "缺陷检测失败", message)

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
        self._refresh_status()

    def _on_reset_exclusions(self) -> None:
        if self._spots is None:
            return
        for index in sorted(self._excluded):
            self._canvas.set_spot_excluded(index, False)
        self._excluded = set()
        self._refresh_status()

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
        self._spots = None
        self._stripes = None
        self._excluded = set()
        self._canvas.clear_dust_spots()
        self._canvas.clear_stripe_bands()
        self._status_label.setText("未检测")
        self._btn_reset.setEnabled(False)
        self._btn_export.setEnabled(False)

    # ------------------------------------------------------------------ #
    # Export
    # ------------------------------------------------------------------ #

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

        spots_mask = self._spots.active_mask(self._excluded)
        stripes_mask = self._stripes.mask if self._stripes is not None else None

        progress = QProgressDialog("正在修复图像...", "取消", 0, 100, self)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.show()

        try:
            image = dust.imread_any(str(source))
            if stripes_mask is not None and stripes_mask.any():
                progress.setLabelText("正在修补竖条纹...")
                progress.setValue(5)
                QApplication.processEvents()
                image = dust.repair_stripes(image, stripes_mask)
            progress.setLabelText("正在修补尘点...")
            dust.repair_image(
                image,
                spots_mask,
                on_progress=lambda f: progress.setValue(10 + int(f * 80)),
                is_cancelled=progress.wasCanceled,
            )
            if self._lama_check.isChecked():
                from negativecutter_core import lama_component, tilted_stripes

                progress.setLabelText("正在修补细线（LaMa）...")
                progress.setValue(91)
                QApplication.processEvents()
                tracks = tilted_stripes.detect_tilted_stripes(
                    image, min_dev=4.5, min_span_ratio=0.15)
                if tracks:
                    image, _ = lama_component.repair_lines(image, tracks)
            if progress.wasCanceled():
                self._status.showMessage("修复已取消，未写出文件")
                return
            progress.setValue(97)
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
        finally:
            progress.close()

        self._status.showMessage(f"已导出修复 TIFF: {output}")


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("NegativeCutter Dust")
    app.setApplicationDisplayName("NegativeCutter Dust")
    app.setStyleSheet(build_stylesheet())
    window = DustWindow()
    window.show()
    if len(sys.argv) > 1:
        from pathlib import Path

        candidate = Path(sys.argv[1])
        if candidate.is_file():
            window._load_image(str(candidate))
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
