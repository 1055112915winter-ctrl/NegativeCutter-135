"""Export options dialog for cropped image export."""

from pathlib import Path

from PyQt6.QtCore import QEasingCurve, QRectF, QSettings, Qt, QTimer, QVariantAnimation
from PyQt6.QtGui import QPainter, QPen
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QLabel,
    QPushButton,
    QGroupBox,
    QHBoxLayout,
    QSlider,
    QVBoxLayout,
    QWidget,
)


def dialog_group(parent_layout, title):
    group = QGroupBox(title)
    parent_layout.addWidget(group)
    form = QFormLayout(group)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    form.setSpacing(10)
    return form


class QualitySlider(QSlider):
    """Use the real value for export while the track and number catch up."""

    def __init__(self, minimum, value):
        super().__init__(Qt.Orientation.Horizontal)
        self.setAccessibleName("JPEG 质量")
        self.setRange(minimum, 100)
        self.setValue(value)
        self.setMinimumWidth(200)
        self.setFixedHeight(72)
        self.display_value = float(self.value())
        self._motion = QVariantAnimation(self)
        self._motion.setDuration(96)
        self._motion.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._motion.valueChanged.connect(self._paint_value)
        self._motion.finished.connect(self._finish)
        self._catchup = QTimer(self)
        self._catchup.setInterval(16)
        self._catchup.setSingleShot(False)
        self._catchup.timeout.connect(self._catchup_step)
        self.valueChanged.connect(self._animate)

    def _finish(self):
        self._catchup.stop()
        self._paint_value(float(self.value()))

    def _catchup_step(self):
        target = float(self.value())
        if abs(target - self.display_value) < 1:
            self._catchup.stop()
            self._paint_value(target)
            return
        self._paint_value(self.display_value + (target - self.display_value) * 0.6)

    def _paint_value(self, value):
        self.display_value = value
        self.update()

    def _animate(self, value):
        self._motion.stop()
        theme = getattr(self.window().parent(), "_nc_appearance", None)
        if not self.isVisible() or (theme and theme.reduced):
            self._paint_value(float(value))
            return
        self._motion.setStartValue(float(self.display_value))
        self._motion.setEndValue(float(value))
        self._motion.start()
        self._catchup.start()

    def _seek(self, event):
        fraction = (event.position().x() - 12) / (self.width() - 24)
        self.setValue(round(self.minimum() + fraction * (100 - self.minimum())))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() >= 24:
            self.setSliderDown(True)
            self._seek(event)

    def mouseMoveEvent(self, event):
        if self.isSliderDown():
            self._seek(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.isSliderDown():
            self._seek(event)
            self.setSliderDown(False)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        palette = self.palette()
        painter.setPen(palette.windowText().color())
        painter.drawText(0, 0, self.width(), 24,
                         Qt.AlignmentFlag.AlignVCenter, "JPEG 质量")
        painter.save()
        painter.setClipRect(0, 0, self.width(), 24)
        low = int(self.display_value)
        for number in (low, low + 1):
            y = (number - self.display_value) * 24
            painter.drawText(QRectF(0, y, self.width(), 24),
                             Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                             str(number))
        painter.restore()

        fraction = (self.display_value - self.minimum()) / (100 - self.minimum())
        x = 12 + fraction * (self.width() - 24)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(palette.mid())
        painter.drawRoundedRect(QRectF(12, 44, self.width() - 24, 8), 4, 4)
        painter.setBrush(palette.highlight())
        painter.drawRoundedRect(QRectF(12, 44, x - 12, 8), 4, 4)
        painter.setBrush(palette.base())
        painter.setPen(QPen(palette.highlight(), 2) if self.hasFocus()
                       else QPen(palette.mid(), 1))
        painter.drawEllipse(QRectF(x - 11.5, 36.5, 23, 23))


class ExportDialog(QDialog):
    """Options dialog for cropped image export."""

    _SETTINGS_ORGANIZATION = "NegativeCutter"
    _SETTINGS_APPLICATION = "NegativeCutter"
    _FORMAT_KEY = "export/default_format"
    _QUALITY_KEY = "export/default_jpeg_quality"
    _COLOR_SPACE_KEY = "export/default_color_space"
    _FORMAT_LABELS = {
        "tif": "TIFF",
        "tiff": "TIFF",
        "jpg": "JPEG",
        "jpeg": "JPEG",
        "png": "PNG",
    }
    _COLOR_SPACE_LABELS = {
        "srgb": "sRGB",
        "adobe rgb": "Adobe RGB",
        "preserve": "保留原始",
        "保留原始": "保留原始",
    }

    @classmethod
    def _settings(cls) -> QSettings:
        return QSettings(cls._SETTINGS_ORGANIZATION, cls._SETTINGS_APPLICATION)

    @classmethod
    def _load_defaults(
        cls,
        default_format: str,
        default_color_space: str,
        default_jpeg_quality: int,
    ) -> tuple[str, str, int]:
        format_label = cls._normalize_format(default_format)
        color_space_label = cls._normalize_color_space(default_color_space)
        jpeg_quality = cls._normalize_quality(default_jpeg_quality)

        settings = cls._settings()
        stored_format = settings.value(cls._FORMAT_KEY, None)
        if isinstance(stored_format, str):
            format_label = cls._normalize_format(stored_format, format_label)

        stored_color_space = settings.value(cls._COLOR_SPACE_KEY, None)
        if isinstance(stored_color_space, str):
            color_space_label = cls._normalize_color_space(
                stored_color_space, color_space_label
            )

        stored_quality = settings.value(cls._QUALITY_KEY, None)
        if stored_quality is not None:
            try:
                jpeg_quality = cls._normalize_quality(stored_quality, jpeg_quality)
            except (TypeError, ValueError):
                pass

        return format_label, color_space_label, jpeg_quality

    @classmethod
    def _save_defaults(
        cls,
        format_label: str,
        color_space_label: str,
        jpeg_quality: int,
    ) -> None:
        settings = cls._settings()
        settings.setValue(cls._FORMAT_KEY, format_label)
        settings.setValue(cls._COLOR_SPACE_KEY, color_space_label)
        settings.setValue(cls._QUALITY_KEY, jpeg_quality)
        settings.sync()

    @classmethod
    def _normalize_format(cls, value: object, fallback: str = "TIFF") -> str:
        return cls._FORMAT_LABELS.get(str(value or "").strip().lower(), fallback)

    @classmethod
    def _normalize_color_space(
        cls, value: object, fallback: str = "sRGB"
    ) -> str:
        return cls._COLOR_SPACE_LABELS.get(str(value or "").strip().lower(), fallback)

    @staticmethod
    def _normalize_quality(value: object, fallback: int = 95) -> int:
        try:
            quality = int(value)
        except (TypeError, ValueError):
            return fallback
        return max(1, min(100, quality))

    def __init__(
        self,
        image_path: str | None = None,
        parent: QWidget | None = None,
        default_format: str = "TIFF",
        default_color_space: str = "sRGB",
        default_jpeg_quality: int = 95,
        instant_count: int = 0,
        instant_photo_available: bool = False,
    ):
        super().__init__(parent)
        self.setWindowTitle("导出裁切图像")
        self.setMinimumWidth(440)
        self._image_path = image_path
        self._instant_count = max(0, int(instant_count))
        default_format, default_color_space, default_jpeg_quality = self._load_defaults(
            default_format,
            default_color_space,
            default_jpeg_quality,
        )

        root = QVBoxLayout(self)
        root.setSpacing(12)
        root.setContentsMargins(20, 20, 20, 20)
        layout = dialog_group(root, "图像")

        self._format_combo = QComboBox()
        self._format_combo.addItems(["TIFF", "JPEG", "PNG"])
        self._format_combo.setCurrentText(default_format)
        self._format_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self._format_combo.setMinimumWidth(100)
        self._format_combo.currentTextChanged.connect(self._on_format_changed)
        layout.addRow("格式", self._format_combo)

        self._quality_spin = QualitySlider(1, default_jpeg_quality)
        layout.addRow(self._quality_spin)
        self._on_format_changed(default_format)

        self._color_space_combo = QComboBox()
        self._color_space_combo.addItems(["sRGB", "Adobe RGB", "保留原始"])
        self._color_space_combo.setCurrentText(default_color_space)
        self._color_space_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self._color_space_combo.setMinimumWidth(120)
        layout.addRow("色彩空间", self._color_space_combo)

        self._instant_target_combo = None
        if self._instant_count > 0:
            self._instant_target_combo = QComboBox()
            self._instant_target_combo.addItem("整张卡片（保留白边）", "card")
            if instant_photo_available:
                self._instant_target_combo.addItem("仅照片区域（去除白边）", "photo")
            else:
                self._instant_target_combo.setToolTip(
                    "部分卡片未识别出照片区域，本次仅可导出整张卡片"
                )
            layout.addRow("拍立得裁切", self._instant_target_combo)

        layout = dialog_group(root, "保存")
        row = QHBoxLayout()
        self._output_dir_edit = QLabel()
        self._output_dir_edit.setTextFormat(Qt.TextFormat.PlainText)
        self._output_dir_edit.setWordWrap(True)
        row.addWidget(self._output_dir_edit, 1)
        pick_btn = QPushButton("选择…")
        pick_btn.clicked.connect(self._pick_dir)
        row.addWidget(pick_btn)
        layout.addRow("输出目录", row)

        self._save_defaults_check = QCheckBox("将当前选项设为默认")
        self._save_defaults_check.setMinimumHeight(40)
        self._save_defaults_check.setToolTip(
            "点击“导出”后保存格式、JPEG 质量和色彩空间；输出目录仍按当前图像确定"
        )
        layout.addRow(self._save_defaults_check)

        btn_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btn_box.accepted.connect(self._accept)
        btn_box.rejected.connect(self.reject)
        ok_btn = btn_box.button(QDialogButtonBox.StandardButton.Ok)
        cancel_btn = btn_box.button(QDialogButtonBox.StandardButton.Cancel)
        if ok_btn is not None:
            ok_btn.setText("导出")
            ok_btn.setObjectName("primary")
        if cancel_btn is not None:
            cancel_btn.setText("取消")

        root.addWidget(btn_box)

        self._output_dir = ""
        self._set_default_dir()

    def _set_default_dir(self):
        if self._image_path:
            default = str(Path(self._image_path).parent / "cropped")
        else:
            default = str(Path.home() / "Desktop")
        self._output_dir = default
        self._output_dir_edit.setText(default)

    def _pick_dir(self):
        d = QFileDialog.getExistingDirectory(self, "选择导出目录", self._output_dir)
        if d:
            self._output_dir = d
            self._output_dir_edit.setText(d)

    def _on_format_changed(self, text: str):
        self._quality_spin.setVisible(text == "JPEG")
        self._quality_spin.setEnabled(text == "JPEG")

    def _accept(self):
        if self._save_defaults_check.isChecked():
            self._save_defaults(
                self._format_combo.currentText(),
                self._color_space_combo.currentText(),
                self._quality_spin.value(),
            )
        self.accept()

    def options(self) -> dict:
        fmt_map = {"TIFF": "tiff", "JPEG": "jpeg", "PNG": "png"}
        cs_map = {"sRGB": "sRGB", "Adobe RGB": "Adobe RGB", "保留原始": "preserve"}
        return {
            "format": fmt_map.get(self._format_combo.currentText(), "tiff"),
            "quality": self._quality_spin.value(),
            "color_space": cs_map.get(self._color_space_combo.currentText(), "sRGB"),
            "output_dir": self._output_dir,
            "crop_target": (
                self._instant_target_combo.currentData()
                if self._instant_target_combo is not None else "card"
            ),
        }
