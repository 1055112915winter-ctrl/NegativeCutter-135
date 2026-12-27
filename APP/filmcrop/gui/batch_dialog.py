"""Batch crop + dust dialog for the standalone app."""

from __future__ import annotations

import sys
from pathlib import Path

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from filmcrop.batch import FORMAT_LABELS, BatchOptions, BatchSummary, run_batch
from filmcrop.gui.export_dialog import QualitySlider, dialog_group
from negativecutter_core import lama_component


class BatchWorker(QThread):
    progress = pyqtSignal(int, str)
    file_done = pyqtSignal(dict)
    finished_ok = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, options: BatchOptions, parent=None):
        super().__init__(parent)
        self._options = options

    def run(self):
        try:
            summary = run_batch(
                self._options,
                on_progress=lambda fraction, message: self.progress.emit(
                    int(max(0.0, min(1.0, fraction)) * 100), message),
                on_file=self.file_done.emit,
                is_cancelled=self.isInterruptionRequested,
            )
            self.finished_ok.emit(summary)
        except Exception as exc:  # surfaced to the dialog
            self.failed.emit(str(exc))


class BatchDialog(QDialog):
    def __init__(self, parent: QWidget | None = None,
                 default_format: str | None = "instax",
                 sources: list[Path] | None = None):
        super().__init__(parent)
        self._sources = [Path(path) for path in (sources or [])]
        self.setWindowTitle(
            f"批量裁切与除尘（{len(self._sources)} 个文件）"
            if self._sources else "批量裁切与除尘")
        self.setMinimumSize(680, 560)
        self._worker: BatchWorker | None = None
        self._build_ui(default_format)
        self._refresh_lama_ui()
        if self._sources:
            self._use_sources()

    def _build_ui(self, default_format: str | None) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 20, 20, 20)
        root.setSpacing(12)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._fields = QWidget()
        groups = QVBoxLayout(self._fields)
        groups.setContentsMargins(0, 0, 0, 0)
        groups.setSpacing(12)
        scroll.setWidget(self._fields)
        root.addWidget(scroll, 4)
        self.resize(680, 760)
        form = dialog_group(groups, "文件夹")

        self._input_edit = QLineEdit()
        self._input_edit.setPlaceholderText("扫描图所在文件夹")
        input_row = QHBoxLayout()
        input_row.addWidget(self._input_edit, 1)
        self._pick_in_btn = QPushButton("选择…")
        self._pick_in_btn.clicked.connect(self._pick_input)
        input_row.addWidget(self._pick_in_btn)
        self._input_label = QLabel("输入文件夹")
        form.addRow(self._input_label, self._wrap(input_row))

        self._output_edit = QLineEdit()
        self._output_edit.setPlaceholderText("裁切与除尘结果输出文件夹")
        output_row = QHBoxLayout()
        output_row.addWidget(self._output_edit, 1)
        pick_out = QPushButton("选择…")
        pick_out.clicked.connect(self._pick_output)
        output_row.addWidget(pick_out)
        form.addRow("输出文件夹", self._wrap(output_row))

        form = dialog_group(groups, "裁切")
        self._format_combo = QComboBox()
        for key, label in FORMAT_LABELS.items():
            self._format_combo.addItem(label, key)
        index = max(0, self._format_combo.findData(default_format))
        self._format_combo.setCurrentIndex(index)
        self._format_combo.currentIndexChanged.connect(self._refresh_mode)
        form.addRow("画幅", self._format_combo)

        self._mode_combo = QComboBox()
        self._mode_combo.addItem("整张卡片（保留白边）", "card")
        self._mode_combo.addItem("仅照片区域", "photo")
        form.addRow("导出范围", self._mode_combo)

        form = dialog_group(groups, "自动修复")
        self._dust_check = QCheckBox("除尘（尘点 + 竖条纹）")
        self._dust_check.setChecked(True)
        form.addRow(self._dust_check)

        self._strength_combo = QComboBox()
        self._strength_combo.addItem("强力（深度除尘 + 毛屑）", True)
        self._strength_combo.addItem("标准（一遍除尘）", False)
        form.addRow("除尘强度", self._strength_combo)

        form = dialog_group(groups, "高级修复")
        self._hairs_check = QCheckBox("修复白色细毛 / 细划痕")
        self._hairs_check.setChecked(True)
        form.addRow(self._hairs_check)

        self._lines_check = QCheckBox("修复斜向 / 彩色细线")
        self._lines_check.setChecked(lama_component.is_installed())
        lines_row = QHBoxLayout()
        lines_row.addWidget(self._lines_check, 1)
        self._btn_lama_install = QPushButton("安装组件…")
        self._btn_lama_install.clicked.connect(self._on_install_lama)
        lines_row.addWidget(self._btn_lama_install)
        form.addRow(self._wrap(lines_row))
        self._lama_hint = QLabel("")
        self._lama_hint.setTextFormat(Qt.TextFormat.PlainText)
        self._lama_hint.setWordWrap(True)
        form.addRow(self._lama_hint)

        form = dialog_group(groups, "输出")
        self._outfmt_combo = QComboBox()
        self._outfmt_combo.addItem("JPEG", "jpg")
        self._outfmt_combo.addItem("TIFF（无损）", "tif")
        form.addRow("输出格式", self._outfmt_combo)

        self._quality_spin = QualitySlider(60, 95)
        self._outfmt_combo.currentIndexChanged.connect(
            lambda: self._quality_spin.setVisible(
                self._outfmt_combo.currentData() == "jpg"))
        form.addRow(self._quality_spin)
        groups.addStretch()

        self._status = QLabel("选择输入/输出文件夹后开始。")
        self._status.setWordWrap(True)
        root.addWidget(self._status)

        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        root.addWidget(self._progress)

        self._log = QPlainTextEdit()
        self._log.setReadOnly(True)
        self._log.setPlaceholderText("处理日志")
        root.addWidget(self._log, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self._start_btn = QPushButton("开始批量处理")
        self._start_btn.setObjectName("primary")
        self._start_btn.setMinimumHeight(36)
        self._start_btn.clicked.connect(self._start)
        buttons.addWidget(self._start_btn)
        self._close_btn = QPushButton("关闭")
        self._close_btn.clicked.connect(self.reject)
        buttons.addWidget(self._close_btn)
        root.addLayout(buttons)

        self._refresh_mode()

    def _refresh_lama_ui(self) -> None:
        if sys.platform != "darwin":
            self._lines_check.setEnabled(True)
            self._btn_lama_install.setEnabled(False)
            self._btn_lama_install.setToolTip("LaMa 组件当前仅提供 macOS 版本")
            self._lines_check.setToolTip("LaMa 组件当前仅提供 macOS 版本，将使用基础细线修复")
            self._lama_hint.setText("LaMa 组件暂仅支持 macOS；当前使用基础细线修复")
            return
        installed = lama_component.is_installed()
        self._lines_check.setEnabled(True)
        if installed:
            self._lines_check.setToolTip("使用 LaMa 组件修补穿过画面内容的细线")
            self._lama_hint.setText("LaMa 组件已安装")
        else:
            self._lines_check.setToolTip(
                "未安装 LaMa 组件：将使用基础细线修复，效果较弱")
            self._lama_hint.setText(
                "未安装 LaMa 组件；可点「安装组件…」选择下载的 ZIP")

    def _on_install_lama(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 LaMa 组件包", "", "ZIP (*.zip);;All Files (*)")
        if not path:
            return
        try:
            lama_component.install_bundle(path)
        except Exception as exc:
            self._lama_hint.setText(f"安装失败：{exc}")
            return
        self._lines_check.setChecked(True)
        self._refresh_lama_ui()
        self._status.setText("LaMa 组件已安装")

    def _use_sources(self) -> None:
        parent = self._sources[0].parent
        self._input_label.setText(f"输入文件（{len(self._sources)}）")
        self._input_edit.setText(parent.as_posix())
        self._input_edit.setEnabled(False)
        self._pick_in_btn.setEnabled(False)
        default_out = parent / "NC批量输出"
        self._output_edit.setText(default_out.as_posix())
        self._log.appendPlainText(
            "已选择 {} 个文件：".format(len(self._sources)))
        for path in self._sources:
            self._log.appendPlainText(f"  {path.name}")

    @staticmethod
    def _wrap(layout) -> QWidget:
        widget = QWidget()
        widget.setLayout(layout)
        layout.setContentsMargins(0, 0, 0, 0)
        return widget

    def _refresh_mode(self) -> None:
        instax = self._format_combo.currentData() == "instax"
        self._mode_combo.setEnabled(instax)

    def _pick_input(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择扫描图文件夹")
        if path:
            self._input_edit.setText(path)

    def _pick_output(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择输出文件夹")
        if path:
            self._output_edit.setText(path)

    def _set_running(self, running: bool) -> None:
        self._fields.setEnabled(not running)
        if not running:
            self._refresh_lama_ui()
        self._start_btn.setEnabled(not running)
        self._close_btn.setEnabled(not running)

    def _start(self) -> None:
        if self._worker is not None:
            return
        input_dir = Path(self._input_edit.text().strip()).expanduser()
        output_dir = Path(self._output_edit.text().strip()).expanduser()
        if self._sources:
            missing = [p for p in self._sources if not p.is_file()]
            if missing:
                self._status.setText(f"有 {len(missing)} 个文件不存在。")
                return
        elif not self._input_edit.text().strip() or not input_dir.is_dir():
            self._status.setText("输入文件夹不存在。")
            return
        if not self._output_edit.text().strip():
            self._status.setText("请选择输出文件夹。")
            return
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._status.setText(f"无法创建输出文件夹: {exc}")
            return

        options = BatchOptions(
            input_dir=None if self._sources else input_dir,
            output_dir=output_dir,
            sources=list(self._sources),
            film_format=self._format_combo.currentData(),
            crop_target=self._mode_combo.currentData() or "card",
            dust=self._dust_check.isChecked(),
            strong=bool(self._strength_combo.currentData()),
            hairs=self._hairs_check.isChecked(),
            lines=self._lines_check.isChecked(),
            fmt=self._outfmt_combo.currentData() or "jpg",
            quality=self._quality_spin.value(),
        )
        self._log.clear()
        self._progress.setValue(0)
        self._set_running(True)
        self._status.setText("正在准备…")
        worker = BatchWorker(options, self)
        self._worker = worker
        worker.progress.connect(self._on_progress)
        worker.file_done.connect(self._on_file)
        worker.finished_ok.connect(self._on_finished)
        worker.failed.connect(self._on_failed)
        worker.start()

    def _on_progress(self, percent: int, message: str) -> None:
        self._progress.setValue(percent)
        self._status.setText(message)

    def _on_file(self, record: dict) -> None:
        name = record.get("file", "?")
        outputs = len(record.get("outputs") or [])
        errors = record.get("errors") or []
        if errors:
            self._log.appendPlainText(f"{name}: {outputs} 张，错误 {len(errors)}")
            for error in errors:
                self._log.appendPlainText(f"  - {error}")
        else:
            self._log.appendPlainText(f"{name}: {outputs} 张")

    def _on_finished(self, summary: BatchSummary) -> None:
        self._worker = None
        self._set_running(False)
        self._progress.setValue(100)
        self._status.setText(
            f"完成：{summary.sources} 个文件，{summary.outputs} 张，"
            f"失败 {len(summary.failed)}，耗时 {summary.elapsed:.1f}s")
        self._log.appendPlainText("批量处理完成。")

    def _on_failed(self, message: str) -> None:
        self._worker = None
        self._set_running(False)
        self._status.setText(f"批量处理失败: {message}")
        self._log.appendPlainText(f"失败: {message}")

    def reject(self) -> None:
        if self._worker is not None:
            self._worker.requestInterruption()
            self._status.setText("正在取消…")
            return
        super().reject()
