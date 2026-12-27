"""NegativeCutter scan review and export workspace."""

from copy import deepcopy
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from PyQt6.QtCore import Qt, QTimer, QSize, QEvent
from PyQt6.QtGui import QAction, QKeySequence, QShortcut, QIcon, QImage, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QStatusBar,
    QToolBar,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from filmcrop.gui.frame_item import MIN_FRAME_SIZE
from filmcrop.gui.image_view import ImageView
from filmcrop.gui.filmstrip_overlay import FilmstripOverlay
from filmcrop.gui.export_dialog import ExportDialog
from filmcrop.gui.logo import create_app_icon
from filmcrop import __version__

# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #
_MAX_UNDO_STEPS = 50

_GLOBAL_ADJUST_DIRECTIONS = ("全部", "上", "下", "左", "右")

_FORMAT_FOR_SUFFIX = {
    ".tif": "TIFF",
    ".tiff": "TIFF",
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".png": "PNG",
}


def _color_space_from_icc(icc_profile: bytes | None) -> str:
    if not icc_profile:
        return "色彩空间未知"
    text = icc_profile.decode("latin-1", errors="ignore").lower()
    if "adobe" in text:
        return "Adobe RGB"
    if "srgb" in text:
        return "sRGB"
    return "保留原始"


def _srgb_icc_profile() -> bytes:
    from PIL import ImageCms

    return ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def _bit_depth_from_image(img) -> int:
    tags = getattr(img, "tag_v2", None)
    bits = tags.get(258) if tags is not None else None
    if isinstance(bits, (tuple, list)) and bits:
        return max(int(value) for value in bits)
    if isinstance(bits, int):
        return bits
    if img.mode in ("I;16", "I;16B", "I;16N", "I"):
        return 16
    return 8


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"NegativeCutter v{__version__}")
        self.setMinimumSize(800, 560)
        self.resize(1160, 800)
        self.setWindowIcon(create_app_icon())

        # State
        self._image_path: str | None = None
        self._frames: list = []
        self._debug_info: dict | None = None
        self._crop_angle: float = 0.0
        self._is_horizontal = True
        self._undo_stack: list = []
        self._redo_stack: list = []
        self._api_thread = None
        self._api_running = False
        self._api_request_count = 0
        self._api_poll_timer = QTimer(self)
        self._api_poll_timer.timeout.connect(self._on_api_poll)
        self._img_w = 0
        self._img_h = 0
        self._dng_tmp_path: str | None = None

        self._originals = {}
        self._preview_source = None
        self._preview_held = False
        self._build_ui()
        self._load_global_adjust_settings()
        self._build_menu()
        self._build_toolbar()
        self._build_statusbar()
        self._build_shortcuts()

    # ------------------------------------------------------------------ #
    # UI helpers
    # ------------------------------------------------------------------ #

    @staticmethod
    def _section_title(text: str) -> QLabel:
        """Create a styled section title label."""
        lbl = QLabel(text)
        lbl.setObjectName("heading")
        return lbl

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QHBoxLayout(central)
        layout.setContentsMargins(24, 16, 24, 16)
        self._splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter.setChildrenCollapsible(False)
        self._splitter.setHandleWidth(24)
        layout.addWidget(self._splitter)

        workspace = QWidget()
        stage = QVBoxLayout(workspace)
        stage.setContentsMargins(0, 0, 0, 0)
        stage.setSpacing(16)
        modes = QHBoxLayout()
        modes.setSpacing(8)
        self._overview = QPushButton("整图")
        self._single = QPushButton("单帧")
        self._preview_btn = QPushButton("成品预览")
        modes.addStretch()
        for button in (self._overview, self._single, self._preview_btn):
            button.setCheckable(True)
            button.setEnabled(False)
            modes.addWidget(button)
        modes.addStretch()
        stage.addLayout(modes)
        self._image_view = ImageView()
        stage.addWidget(self._image_view, 1)
        self._preview = QLabel(self._image_view.viewport())
        self._preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview.setAutoFillBackground(True)
        self._preview.setObjectName("cropPreview")
        self._preview.hide()
        self._image_view.installEventFilter(self)
        self._overview.clicked.connect(lambda: self._focus(-1))
        self._single.clicked.connect(lambda: self._focus(self._frame_list.currentRow()))
        self._preview_btn.clicked.connect(self._toggle_preview)
        self._preview_btn.setToolTip("按住空格预览成品")
        self._image_view.focus_changed.connect(self._focus_changed)
        self._image_view.preview_requested.connect(self._hold_preview)
        self._frame_list = QListWidget()
        self._frame_list.setFlow(QListWidget.Flow.LeftToRight)
        self._frame_list.setWrapping(False)
        self._frame_list.setIconSize(QSize(48, 48))
        self._frame_list.setFixedHeight(96)
        self._frame_list.setHorizontalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self._frame_list.currentRowChanged.connect(self._on_frame_selected)
        self._image_view.frame_selected.connect(self._frame_list.setCurrentRow)
        self._frame_list.itemDoubleClicked.connect(lambda _: self._focus(self._frame_list.currentRow()))
        self._filmstrip_overlay = FilmstripOverlay(self._frame_list, self._image_view)
        self._splitter.addWidget(workspace)
        self._splitter.setStretchFactor(0, 1)

        self._panel = QWidget()
        self._panel.setObjectName("panel")
        panel_layout = QVBoxLayout(self._panel)
        panel_layout.setContentsMargins(16, 16, 16, 16)
        panel_layout.setSpacing(24)
        c1 = QVBoxLayout()
        c1.setSpacing(0)
        panel_layout.addLayout(c1)
        c1.addWidget(self._section_title("帧检测"))

        def setting(title, control):
            row = QHBoxLayout()
            row.addWidget(QLabel(title))
            row.addStretch()
            control.setMinimumWidth(152)
            row.addWidget(control)
            c1.addLayout(row)

        self._film_format_combo = QComboBox()
        self._film_format_combo.setMinimumHeight(40)
        self._film_format_combo.setToolTip("明确选择画幅可避免 35mm 与 120 6×9 的 3:2 比例歧义")
        self._film_format_combo.addItem("自动判断", None)
        self._film_format_combo.addItem("135 (35mm)", "35mm")
        self._film_format_combo.addItem("120 6×4.5", "645")
        self._film_format_combo.addItem("120 6×6", "6x6")
        self._film_format_combo.addItem("120 6×7", "6x7")
        self._film_format_combo.addItem("120 6×8", "6x8")
        self._film_format_combo.addItem("120 6×9", "6x9")
        self._film_format_combo.addItem("Instax / 拍立得", "instax")
        self._film_format_combo.setCurrentIndex(1)
        setting("画幅", self._film_format_combo)
        self._border = QCheckBox()
        self._border.setAccessibleName("带边框识别")
        self._border_row = QWidget()
        self._border_row.setObjectName("coordBox")
        border_layout = QHBoxLayout(self._border_row)
        border_layout.setContentsMargins(0, 0, 0, 0)
        border_layout.addWidget(QLabel("带边框识别"))
        border_layout.addStretch()
        border_layout.addWidget(self._border)
        self._border_row.hide()
        self._border.toggled.connect(self._switch_target)
        c1.addWidget(self._border_row)
        self._frame_count_spin = QSpinBox()
        self._frame_count_spin.setRange(0, 20)
        self._frame_count_spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self._frame_count_spin.setValue(6)
        self._frame_count_spin.setToolTip("0 = 自动检测")
        self._frame_count_spin.setSpecialValueText("自动")
        setting("预期帧数", self._frame_count_spin)
        self._film_format_combo.currentIndexChanged.connect(self._on_film_format_changed)

        self._btn_detect = QPushButton("检测帧")
        self._btn_detect.setEnabled(False)
        self._btn_detect.clicked.connect(self._on_detect)
        c1.addWidget(self._btn_detect)

        self._btn_batch = QPushButton("批量处理")
        self._btn_batch.setToolTip("对整个文件夹做裁切与除尘")
        self._btn_batch.clicked.connect(self._on_batch)
        c2 = QVBoxLayout()
        c2.setSpacing(8)
        panel_layout.addLayout(c2)
        c2.addWidget(self._section_title("边界微调"))
        self._coord_box = QWidget()
        self._coord_box.setObjectName("coordBox")
        coord_grid = QGridLayout(self._coord_box)
        coord_grid.setContentsMargins(0, 0, 0, 0)
        coord_grid.setSpacing(0)
        self._coord_spins = {}
        for i, (title, key) in enumerate(zip("上下左右", ("top", "bottom", "left", "right"))):
            spin = QSpinBox()
            spin.setRange(0, 99999)
            spin.setKeyboardTracking(False)
            spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
            spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
            spin.setFixedWidth(152)
            spin.valueChanged.connect(lambda val, k=key: self._on_spinbox_changed(k, val))
            self._coord_spins[key] = spin
            coord_grid.addWidget(QLabel(title), i, 0)
            coord_grid.addWidget(spin, i, 1)
        coord_grid.setColumnStretch(0, 1)
        c2.addWidget(self._coord_box)
        self._coord_box.setEnabled(False)

        self._restore = QPushButton("重置当前帧")
        self._restore.clicked.connect(self._restore_frame)
        c2.addWidget(self._restore)
        self._btn_add_frame = QPushButton("添加帧")
        self._btn_add_frame.clicked.connect(self._on_add_frame)
        c2.addWidget(self._btn_add_frame)
        self._btn_del_frame = QPushButton("删除当前帧")
        self._btn_del_frame.clicked.connect(self._on_del_frame)

        more = QPushButton("全局调整")
        more.setCheckable(True)
        panel_layout.addWidget(more)
        drawer = QWidget()
        drawer.setObjectName("coordBox")
        drawer.hide()
        more.toggled.connect(drawer.setVisible)
        panel_layout.addWidget(drawer)
        c3 = QVBoxLayout(drawer)
        c3.setContentsMargins(0, 0, 0, 0)
        adj_layout = QHBoxLayout()
        adj_layout.setSpacing(8)
        self._adj_dir = QComboBox()
        self._adj_dir.addItems(list(_GLOBAL_ADJUST_DIRECTIONS))
        adj_layout.addWidget(self._adj_dir)
        self._adj_px = QSpinBox()
        self._adj_px.setRange(-200, 200)
        self._adj_px.setValue(0)
        self._adj_px.setSuffix(" px")
        self._adj_px.setToolTip("正数 = 向外扩张，负数 = 向内收缩")
        adj_layout.addWidget(self._adj_px)
        self._btn_adj_apply = QPushButton("应用")
        self._btn_adj_apply.setEnabled(False)
        self._btn_adj_apply.clicked.connect(self._on_global_adjust)
        adj_layout.addWidget(self._btn_adj_apply)
        c3.addLayout(adj_layout)

        self._btn_export_json = QPushButton("保存坐标数据")
        self._btn_export_json.setEnabled(False)
        self._btn_export_json.clicked.connect(self._on_export_json)
        self._btn_export_json.setToolTip("导出 JSON 坐标文件，供其他程序读取")


        self._btn_export_xmp = QPushButton("保存裁切信息 (Lightroom)")
        self._btn_export_xmp.setEnabled(False)
        self._btn_export_xmp.clicked.connect(self._on_export_xmp)
        self._btn_export_xmp.setToolTip("导出 XMP 元数据，Lightroom 可直接读取")


        self._btn_export_images = QPushButton("导出")
        self._btn_export_images.setObjectName("primary")
        self._btn_export_images.setEnabled(False)
        self._btn_export_images.clicked.connect(self._on_export_images)
        panel_layout.addStretch()
        panel_layout.addWidget(self._btn_del_frame)
        self._update_export_buttons()

        # Wrap panel in scroll area so it never gets squashed
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setMinimumWidth(304)
        scroll.setWidget(self._panel)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self._splitter.addWidget(scroll)
        self._splitter.setStretchFactor(1, 0)
        self._splitter.setSizes([840, 320])

    def _build_menu(self):
        menu_bar = self.menuBar()

        file_menu = menu_bar.addMenu("文件 (&F)")
        open_act = QAction("打开 (&O)...", self)
        open_act.setShortcut(QKeySequence.StandardKey.Open)
        open_act.triggered.connect(self._on_open)
        file_menu.addAction(open_act)
        file_menu.addSeparator()

        export_menu = file_menu.addMenu("导出 (&E)")
        export_json_act = QAction("坐标数据 (&J)", self)
        export_json_act.setShortcut(QKeySequence("Ctrl+J"))
        export_json_act.triggered.connect(self._on_export_json)
        export_menu.addAction(export_json_act)

        export_xmp_act = QAction("裁切信息 (Lightroom) (&X)", self)
        export_xmp_act.setShortcut(QKeySequence("Ctrl+Shift+J"))
        export_xmp_act.triggered.connect(self._on_export_xmp)
        export_menu.addAction(export_xmp_act)

        export_menu.addSeparator()
        export_images_act = QAction("裁切图像 (&C)...", self)
        export_images_act.setShortcut(QKeySequence("Ctrl+Shift+E"))
        export_images_act.triggered.connect(self._on_export_images)
        export_menu.addAction(export_images_act)

        file_menu.addSeparator()
        exit_act = QAction("退出 (&X)", self)
        exit_act.setShortcut(QKeySequence.StandardKey.Quit)
        exit_act.triggered.connect(self.close)
        file_menu.addAction(exit_act)

        view_menu = menu_bar.addMenu("视图 (&V)")
        reset_zoom_act = QAction("重置缩放 (&R)", self)
        reset_zoom_act.setShortcut("Ctrl+0")
        reset_zoom_act.triggered.connect(self._image_view.reset_zoom)
        view_menu.addAction(reset_zoom_act)

        tools_menu = menu_bar.addMenu("工具 (&T)")
        detect_act = QAction("检测帧 (&D)", self)
        detect_act.setShortcut(QKeySequence("Ctrl+D"))
        detect_act.triggered.connect(self._on_detect)
        tools_menu.addAction(detect_act)
        tools_menu.addSeparator()
        export_tuning_act = QAction("导出调优数据...", self)
        export_tuning_act.triggered.connect(self._on_export_tuning)
        tools_menu.addAction(export_tuning_act)
        tools_menu.addSeparator()
        self._act_start_api = QAction("启动 API 服务器", self)
        self._act_start_api.triggered.connect(self._on_start_api)
        tools_menu.addAction(self._act_start_api)
        self._act_stop_api = QAction("停止 API 服务器", self)
        self._act_stop_api.setEnabled(False)
        self._act_stop_api.triggered.connect(self._on_stop_api)
        tools_menu.addAction(self._act_stop_api)

        help_menu = menu_bar.addMenu("帮助 (&H)")
        feedback_act = QAction("问题反馈 (&F)...", self)
        feedback_act.triggered.connect(self._export_feedback)
        help_menu.addAction(feedback_act)

    def _build_toolbar(self):
        tb = QToolBar("Main")
        self.addToolBar(tb)
        tb.setMovable(False)

        btn_open = QPushButton("打开")
        btn_open.clicked.connect(self._on_open)
        tb.addWidget(btn_open)
        tb.addWidget(self._btn_batch)
        fit = QPushButton("适屏")
        fit.clicked.connect(self._image_view.reset_zoom)
        tb.addWidget(fit)
        spacer = QWidget()
        spacer.setObjectName("coordBox")
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        tb.addWidget(spacer)
        tb.addWidget(self._btn_export_images)

    def _build_statusbar(self):
        self._status = QStatusBar()
        self.setStatusBar(self._status)
        self._status.showMessage("打开扫描图像")

    def _build_shortcuts(self):
        QShortcut(QKeySequence("Ctrl+Z"), self, activated=self._undo)
        QShortcut(QKeySequence("Ctrl+Shift+Z"), self, activated=self._redo)

    # ------------------------------------------------------------------ #
    # Actions
    # ------------------------------------------------------------------ #

    def _on_open(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "打开扫描图像", "",
            "Images (*.tif *.tiff *.jpg *.jpeg *.png *.dng *.fff);;All Files (*)",
        )
        if not path:
            return
        self._load_image(path)

    def _load_image(self, path: str):
        self._preview_source = None
        self._toggle_preview(False)
        self._cleanup_dng_tmp()

        suffix = Path(path).suffix.lower()
        progress = QProgressDialog("正在打开图像...", "取消", 0, 0, self)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.setValue(0)
        progress.show()
        QApplication.processEvents()

        try:
            if suffix in (".dng", ".fff"):
                source_fmt, bit_depth = self._load_dng(path, progress)
            else:
                source_fmt, bit_depth = self._load_standard_image(path, progress)
        except Exception as e:
            self._status.showMessage(f"图像读取失败: {e}")
            self._reset_image_state()
            return
        finally:
            progress.close()

        self._image_path = path
        self._clear_edit_history()
        self._source_fmt = source_fmt
        self._source_bit_depth = bit_depth
        self._btn_export_json.setText(
            "导出原始 DNG 坐标" if suffix == ".dng" else "保存坐标数据"
        )
        self._img_w, self._img_h = self._image_view.image_size()
        self._is_horizontal = self._img_w >= self._img_h
        loader_note = f" ({self._dng_loader})" if suffix == ".dng" else ""
        self._status.showMessage(
            f"{Path(path).name}  {self._img_w}×{self._img_h}  {bit_depth}bit{loader_note}"
        )
        self._btn_detect.setEnabled(True)
        self._frames = []
        for key, max_val in (("top", self._img_h), ("bottom", self._img_h),
                             ("left", self._img_w), ("right", self._img_w)):
            self._coord_spins[key].setMaximum(max_val)
        self._update_frame_list()
        self._update_export_buttons()

    def _cleanup_dng_tmp(self):
        tmp = self._dng_tmp_path
        if tmp and os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
        self._dng_tmp_path = None

    def _reset_image_state(self):
        self._cleanup_dng_tmp()
        self._image_path = None
        self._preview_source = None
        self._toggle_preview(False)
        self._btn_export_json.setText("保存坐标数据")
        self._img_w = self._img_h = 0
        self._frames = []
        self._image_view.clear_image()
        self._clear_edit_history()
        self._btn_detect.setEnabled(False)
        self._update_frame_list()
        self._update_export_buttons()

    def _load_dng(self, path: str, progress: QProgressDialog) -> tuple[str, int]:
        from filmcrop.detector import load_dng_preview_array, load_fff_preview_array
        from filmcrop._vendor import tifffile
        from PIL import Image as PILImage

        is_fff = Path(path).suffix.lower() == ".fff"
        progress.setLabelText("正在解码 FFF..." if is_fff else "正在解码 DNG...")
        QApplication.processEvents()
        if is_fff:
            arr, loader, bit_depth = load_fff_preview_array(path)
        else:
            arr, loader, bit_depth = load_dng_preview_array(path)
        progress.setLabelText(f"正在生成预览 ({loader})...")
        QApplication.processEvents()

        fd, tmp_path = tempfile.mkstemp(suffix=".tif", prefix="negativecutter_dng_")
        os.close(fd)
        self._dng_tmp_path = tmp_path
        if arr.ndim == 3 and arr.shape[2] >= 3:
            rgb = arr[:, :, :3]
            if bit_depth > 8:
                icc_profile = _srgb_icc_profile()
                tifffile.imwrite(
                    tmp_path,
                    rgb,
                    photometric="rgb",
                    metadata=None,
                    extratags=[(34675, "B", len(icc_profile), icc_profile, False)],
                )
            else:
                PILImage.fromarray(rgb.astype("uint8"), mode="RGB").save(tmp_path)
        elif arr.ndim == 3 and arr.shape[2] == 1:
            gray = arr[:, :, 0]
            if bit_depth > 8:
                tifffile.imwrite(tmp_path, gray, metadata=None)
            else:
                PILImage.fromarray(gray.astype("uint8"), mode="L").save(tmp_path)
        elif arr.ndim == 2:
            if bit_depth > 8:
                tifffile.imwrite(tmp_path, arr, metadata=None)
            else:
                PILImage.fromarray(arr.astype("uint8"), mode="L").save(tmp_path)
        else:
            raise ValueError(f"Unsupported DNG preview array shape: {arr.shape}")
        self._dng_loader = loader
        self._source_color_space = "sRGB"
        self._image_view.load_image(tmp_path)
        return "TIFF", bit_depth

    def _load_standard_image(self, path: str, progress: QProgressDialog) -> tuple[str, int]:
        from PIL import Image as PILImage

        progress.setLabelText("正在读取图像...")
        QApplication.processEvents()
        bit_depth = 8
        with PILImage.open(path) as img:
            bit_depth = _bit_depth_from_image(img)
            suffix = Path(path).suffix.lower()
            source_fmt = _FORMAT_FOR_SUFFIX.get(suffix, "TIFF")
            if source_fmt == "JPEG":
                q = img.info.get("quality")
                if isinstance(q, int) and 1 <= q <= 100:
                    self._source_jpeg_quality = q
            self._source_color_space = _color_space_from_icc(img.info.get("icc_profile"))

        progress.setLabelText("正在加载到画布...")
        QApplication.processEvents()
        self._image_view.load_image(path)
        return source_fmt, bit_depth

    def _on_batch(self):
        from filmcrop.gui.batch_dialog import BatchDialog

        dialog = BatchDialog(
            self,
            default_format=self._film_format_combo.currentData() or "instax",
        )
        dialog.exec()

    def _on_detect(self):
        if not self._image_path:
            return
        expected = self._frame_count_spin.value()
        self._btn_detect.setEnabled(False)
        self._status.showMessage("正在检测帧边界...")
        QTimer.singleShot(50, lambda: self._do_detect(expected))

    def _on_film_format_changed(self):
        self._border_row.setVisible(self._film_format_combo.currentData() == "instax")
        if self._film_format_combo.currentData() in (None, "instax"):
            self._frame_count_spin.setValue(0)

    def _do_detect(self, expected: int):
        if self._image_path is None:
            return
        from filmcrop.detector import analyze_image
        from negativecutter_core.formats import format_aspect_ratio
        import traceback

        try:
            import psutil
            HAS_PSUTIL = True
        except ImportError:
            HAS_PSUTIL = False

        progress = QProgressDialog("正在检测帧边界...", None, 0, 0, self)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.setCancelButton(None)
        progress.show()
        QApplication.processEvents()

        t0 = time.time()
        mem_before = psutil.Process().memory_info().rss / 1024 / 1024 if HAS_PSUTIL else 0
        try:
            film_format = self._film_format_combo.currentData()
            result = analyze_image(
                self._image_path,
                expected_frames=expected,
                include_review_frames=True,
                aspect_ratio=format_aspect_ratio(film_format),
                film_format=film_format,
            )
            detected_frames = result.get("frames", [])
            self._debug_info = result.get("debug")
            self._crop_angle = result.get("cropAngle", 0.0)
        except Exception as e:
            from filmcrop import diagnostics

            tb = traceback.format_exc()
            code = diagnostics.classify_exception(e)
            diagnostics.record_error(code, str(e), context="detect")
            self._status.showMessage(f"检测失败: {e}")
            self._show_error_dialog("检测失败", code, str(e), detail=tb)
            return
        finally:
            progress.close()
            self._btn_detect.setEnabled(True)

        elapsed = time.time() - t0
        if not detected_frames:
            from filmcrop import diagnostics
            from negativecutter_core.errors import classify

            message = result.get("error", "未检测到可用帧，请调整预期帧数后重试。")
            diagnostics.record_error("NO_FRAMES_DETECTED", message, context="detect")
            self._status.showMessage(message)
            QMessageBox.warning(
                self, "检测失败", f"{message}\n\n建议: {classify('NO_FRAMES_DETECTED').hint}"
            )
            return

        self._clear_edit_history()
        self._frames = deepcopy(detected_frames)
        self._originals = {f["index"]: deepcopy(f) for f in self._frames}
        instant = [f for f in self._frames if f.get("corners")]
        available = all(f.get("photoBox") for f in instant)
        self._border.setEnabled(available)
        if not available:
            self._border.setChecked(True)
        self._set_target()
        self._toggle_preview(False)
        self._image_view.clear_overlays()
        self._image_view.reset_zoom()
        mem_info = ""
        if HAS_PSUTIL:
            mem_after = psutil.Process().memory_info().rss / 1024 / 1024
            mem_info = f"  内存 +{mem_after - mem_before:.1f}MB"
        if result.get("needsReview"):
            self._status.showMessage(
                f"检测到 {len(self._frames)} 帧（低置信度，请检查并调整）  "
                f"耗时 {elapsed:.2f}s{mem_info}"
            )
        else:
            self._status.showMessage(f"检测到 {len(self._frames)} 帧  耗时 {elapsed:.2f}s{mem_info}")

        self._update_frame_list()
        self._update_export_buttons()
        self._draw_frame_overlays()

    def _focus(self, row):
        self._toggle_preview(False)
        self._image_view.focus_frame(row)
        self._image_view.setFocus()

    def _focus_changed(self, row):
        self._overview.setChecked(row < 0)
        self._single.setChecked(row >= 0)
        self._toggle_preview(False)

    def eventFilter(self, obj, event):
        if obj is self._image_view:
            if event.type() == QEvent.Type.KeyRelease and event.key() == Qt.Key.Key_Space:
                if not event.isAutoRepeat() and self._preview_held:
                    self._toggle_preview(False)
            elif event.type() == QEvent.Type.FocusOut and self._preview_held:
                self._toggle_preview(False)
            elif event.type() == QEvent.Type.Resize and not self._preview.isHidden():
                self._toggle_preview(False)
        return super().eventFilter(obj, event)

    def _hold_preview(self, row):
        if self._preview.isHidden():
            self._preview_held = True
            self._toggle_preview(True)

    def _toggle_preview(self, visible):
        row = self._frame_list.currentRow()
        if visible and 0 <= row < len(self._frames):
            try:
                pix = self._crop_pixmap(row)
            except (ValueError, RuntimeError, OSError) as error:
                self._status.showMessage(str(error))
                pix = QPixmap()
            if not pix.isNull():
                self._preview.setGeometry(self._image_view.viewport().rect())
                self._preview.setPixmap(pix.scaled(
                    self._preview.size(), Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation))
                self._preview.raise_()
                self._preview.show()
                self._preview_btn.setChecked(True)
                return
        self._preview_held = False
        self._preview.hide()
        self._preview.clear()
        self._preview_btn.setChecked(False)

    def _preview_array(self, row):
        """Map source coordinates onto a bounded RGB proxy, never a widget rectangle."""
        from filmcrop.export import render_instant
        if self._preview_source is None:
            pm = self._image_view._pixmap_item.pixmap()
            if pm.isNull():
                return None
            if max(pm.width(), pm.height()) > 3072:
                pm = pm.scaled(3072, 3072, Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
            img = pm.toImage().convertToFormat(QImage.Format.Format_RGB888)
            raw = np.frombuffer(img.constBits().asstring(img.sizeInBytes()), dtype=np.uint8)
            self._preview_source = raw.reshape(img.height(), img.bytesPerLine())[
                :, :img.width()*3].reshape(img.height(), img.width(), 3)
        source = self._preview_source
        sx, sy = source.shape[1] / self._img_w, source.shape[0] / self._img_h
        frame = self._frames[row]
        if frame.get("corners"):
            proxy = dict(frame)
            for key in ("corners", "photoBox"):
                if frame.get(key):
                    proxy[key] = [[x*sx, y*sy] for x, y in frame[key]]
            return render_instant(source, proxy, "card")
        return source[round(frame["top"]*sy):round(frame["bottom"]*sy),
                      round(frame["left"]*sx):round(frame["right"]*sx)]

    def _crop_pixmap(self, row):
        pixels = self._preview_array(row)
        if pixels is None or not pixels.size:
            return QPixmap()
        pixels = np.ascontiguousarray(pixels)
        h, w = pixels.shape[:2]
        return QPixmap.fromImage(QImage(pixels.data, w, h, 3*w, QImage.Format.Format_RGB888))

    @staticmethod
    def _quad_key(frame):
        return "photoBox" if frame.get("cropTarget") == "photo" else "corners"

    def _sync_bounds(self, frame):
        points = frame.get(self._quad_key(frame))
        if points:
            x, y = zip(*points)
            frame.update(left=round(min(x)), top=round(min(y)),
                         right=round(max(x)), bottom=round(max(y)))
        self._recalc_relative(frame)

    def _resize_quad(self, frame, old):
        key = self._quad_key(frame)
        if not frame.get(key):
            return
        # Rescale in source space without straightening a tilted frame.
        points = np.asarray(frame[key], dtype=float)
        for axis, (lo, hi) in enumerate((("left", "right"), ("top", "bottom"))):
            if (frame[lo], frame[hi]) == (old[lo], old[hi]):
                continue
            values = points[:, axis]
            extent = np.ptp(values)
            if extent > 0:
                points[:, axis] = frame[lo] + (values-values.min()) * (frame[hi]-frame[lo]) / extent
        frame[key] = points.tolist()

    def _set_target(self):
        for frame in self._frames:
            if frame.get("corners"):
                frame["cropTarget"] = "card" if self._border.isChecked() or not frame.get("photoBox") else "photo"
                self._sync_bounds(frame)

    def _switch_target(self):
        if not self._frames:
            return
        self._set_target()
        self._refresh_review()

    def _restore_frame(self):
        row = self._frame_list.currentRow()
        if row < 0:
            return
        frame = self._frames[row]
        original = self._originals.get(frame["index"])
        if original is None:
            return
        self._push_undo()
        if frame.get("corners"):
            key = self._quad_key(frame)
            frame[key] = deepcopy(original[key])
            self._sync_bounds(frame)
        else:
            self._frames[row] = dict(deepcopy(original), index=row+1)
        self._refresh_review()

    def _refresh_review(self):
        focused = self._image_view._focused_idx >= 0
        self._toggle_preview(False)
        self._update_frame_list()
        self._update_export_buttons()
        self._draw_frame_overlays()
        if focused and self._frames:
            self._focus(self._frame_list.currentRow())

    def _update_frame_list(self):
        previous_row = self._frame_list.currentRow()
        self._frame_list.blockSignals(True)
        self._frame_list.clear()
        for row, f in enumerate(self._frames):
            w = f["right"] - f["left"]
            h = f["bottom"] - f["top"]
            label = f"帧 {f['index']}    {w}×{h} px"
            item = QListWidgetItem(f"{row + 1:02}")
            pix = self._crop_pixmap(row)
            if not pix.isNull():
                item.setIcon(QIcon(pix.scaled(96, 96, Qt.AspectRatioMode.KeepAspectRatio,
                                              Qt.TransformationMode.SmoothTransformation)))
            item.setToolTip(
                f"{label}\nTop: {f['top']}  Bottom: {f['bottom']}\n"
                f"Left: {f['left']}  Right: {f['right']}\n"
                f"相对: T={f.get('relativeTop', 0):.3f} B={f.get('relativeBottom', 1):.3f} "
                f"L={f.get('relativeLeft', 0):.3f} R={f.get('relativeRight', 1):.3f}"
            )
            self._frame_list.addItem(item)
        if self._frames:
            target_row = previous_row if previous_row >= 0 else 0
            self._frame_list.setCurrentRow(min(target_row, len(self._frames) - 1))
        else:
            self._frame_list.setCurrentRow(-1)

        self._frame_list.blockSignals(False)
        self._on_frame_selected(self._frame_list.currentRow())

    def _update_export_buttons(self):
        has = bool(self._frames)
        for control in (self._overview, self._single, self._preview_btn, self._restore):
            control.setEnabled(has)
        self._overview.setChecked(self._image_view._focused_idx < 0)
        self._filmstrip_overlay.set_bar_visible(has)
        self._image_view._fit_timer.start(0)
        self._btn_export_json.setEnabled(has)
        self._btn_export_xmp.setEnabled(has)
        self._btn_export_images.setEnabled(has)
        self._btn_add_frame.setEnabled(has)
        self._btn_del_frame.setEnabled(has and len(self._frames) > 1)
        self._coord_box.setEnabled(has)
        self._btn_adj_apply.setEnabled(has)
        for spin in self._coord_spins.values():
            spin.setEnabled(has)

    def _draw_frame_overlays(self):
        if not self._frames:
            self._image_view.clear_overlays()
            return
        sel = self._frame_list.currentRow()
        if sel < 0:
            sel = 0
        self._image_view.set_frame_overlays(
            self._frames, selected_idx=sel,
            on_frame_changed=self._on_canvas_frame_changed
        )
        self._sync_spinboxes(sel)

    def _on_frame_selected(self, row: int):
        if 0 <= row < len(self._frames):
            if self._image_view._focused_idx not in (-1, row) and row < len(self._image_view._frame_items):
                self._image_view.focus_frame(row)
            self._image_view.select_frame(row)
            if not self._preview.isHidden():
                self._toggle_preview(True)
            self._btn_del_frame.setEnabled(len(self._frames) > 1)
            self._sync_spinboxes(row)

    def _sync_spinboxes(self, row: int):
        """Load current frame coords into spinboxes without triggering signals."""
        if not (0 <= row < len(self._frames)):
            return
        f = self._frames[row]
        for key, spin in self._coord_spins.items():
            spin.blockSignals(True)
            spin.setValue(f.get(key, 0))
            spin.blockSignals(False)

    def _on_spinbox_changed(self, key: str, val: int):
        """User edited a coordinate via spinbox."""
        row = self._frame_list.currentRow()
        if not (0 <= row < len(self._frames)):
            return
        self._push_undo()
        f = self._frames[row]
        old = dict(f)
        if key in ("top", "left"):
            opposite = {"top": "bottom", "left": "right"}[key]
            f[key] = max(0, min(val, f[opposite] - MIN_FRAME_SIZE))
        else:
            opposite = {"bottom": "top", "right": "left"}[key]
            limit = self._img_h if key == "bottom" else self._img_w
            f[key] = min(limit, max(val, f[opposite] + MIN_FRAME_SIZE))
        self._resize_quad(f, old)
        self._recalc_relative(f)
        self._update_frame_list()
        self._image_view.update_frame_geometry(row)
        self._sync_spinboxes(row)

    def _on_canvas_frame_changed(
        self,
        idx: int,
        released: bool = False,
        previous_frame: dict | None = None,
    ):
        """Callback from ImageView when user drags a frame edge."""
        if not (0 <= idx < len(self._frames)):
            return
        if released and previous_frame is not None:
            snapshot = [dict(f) for f in self._frames]
            snapshot[idx] = dict(previous_frame)
            self._recalc_relative(snapshot[idx])
            self._push_undo(snapshot)
        self._sync_bounds(self._frames[idx])
        self._sync_spinboxes(idx)
        if released:
            self._update_frame_list()
        self._image_view.update_frame_geometry(idx)

    def _recalc_relative(self, f: dict):
        """Recompute relative coords after pixel change."""
        f["relativeTop"] = round(f["top"] / self._img_h, 6) if self._img_h else 0.0
        f["relativeBottom"] = round(f["bottom"] / self._img_h, 6) if self._img_h else 1.0
        f["relativeLeft"] = round(f["left"] / self._img_w, 6) if self._img_w else 0.0
        f["relativeRight"] = round(f["right"] / self._img_w, 6) if self._img_w else 1.0

    # ------------------------------------------------------------------ #
    # Undo / Redo
    # ------------------------------------------------------------------ #

    def _clear_edit_history(self):
        self._undo_stack.clear()
        self._redo_stack.clear()

    def _push_undo(self, snapshot: list[dict] | None = None):
        state = snapshot if snapshot is not None else self._frames
        self._undo_stack.append((deepcopy(state), self._originals.copy()))
        if len(self._undo_stack) > _MAX_UNDO_STEPS:
            self._undo_stack.pop(0)
        self._redo_stack.clear()

    def _undo(self):
        if not self._undo_stack:
            return
        self._redo_stack.append((deepcopy(self._frames), self._originals.copy()))
        self._frames, self._originals = self._undo_stack.pop()
        self._set_target()
        self._refresh_review()
        self._status.showMessage("已撤销")

    def _redo(self):
        if not self._redo_stack:
            return
        self._undo_stack.append((deepcopy(self._frames), self._originals.copy()))
        self._frames, self._originals = self._redo_stack.pop()
        self._set_target()
        self._refresh_review()
        self._status.showMessage("已重做")

    # ------------------------------------------------------------------ #
    # Frame management
    # ------------------------------------------------------------------ #

    def _renumber_frames(self):
        for i, fr in enumerate(self._frames, start=1):
            fr["index"] = i

    def _on_add_frame(self):
        if not self._frames:
            return
        self._push_undo()
        row = self._frame_list.currentRow()
        if row < 0:
            row = len(self._frames) - 1
        cur = self._frames[row]
        if cur.get("corners"):
            new_frame = deepcopy(cur)
        elif self._is_horizontal:
            mid = (cur["left"] + cur["right"]) // 2
            new_frame = {
                "index": 0, "top": cur["top"], "bottom": cur["bottom"],
                "left": mid, "right": cur["right"],
                "relativeTop": cur["relativeTop"], "relativeBottom": cur["relativeBottom"],
                "relativeLeft": round(mid / self._img_w, 6) if self._img_w else 0,
                "relativeRight": cur["relativeRight"],
            }
            cur["right"] = mid
            cur["relativeRight"] = round(mid / self._img_w, 6) if self._img_w else 0
        else:
            mid = (cur["top"] + cur["bottom"]) // 2
            new_frame = {
                "index": 0, "top": mid, "bottom": cur["bottom"],
                "left": cur["left"], "right": cur["right"],
                "relativeTop": round(mid / self._img_h, 6) if self._img_h else 0,
                "relativeBottom": cur["relativeBottom"],
                "relativeLeft": cur["relativeLeft"],
                "relativeRight": cur["relativeRight"],
            }
            cur["bottom"] = mid
            cur["relativeBottom"] = round(mid / self._img_h, 6) if self._img_h else 0

        originals = [self._originals.get(f["index"], deepcopy(f)) for f in self._frames]
        originals.insert(row + 1, deepcopy(new_frame))
        self._originals = dict(enumerate(originals, 1))
        self._frames.insert(row + 1, new_frame)
        self._renumber_frames()
        self._update_frame_list()
        self._frame_list.setCurrentRow(row + 1)
        self._draw_frame_overlays()
        self._status.showMessage(f"添加帧 {row + 2}")

    def _on_del_frame(self):
        if len(self._frames) <= 1:
            return
        self._push_undo()
        row = self._frame_list.currentRow()
        if row < 0:
            row = len(self._frames) - 1
        originals = [self._originals.get(f["index"], deepcopy(f)) for f in self._frames]
        del originals[row]
        self._originals = dict(enumerate(originals, 1))
        del self._frames[row]
        self._renumber_frames()
        self._update_frame_list()
        new_row = min(row, len(self._frames) - 1)
        self._frame_list.setCurrentRow(new_row)
        self._draw_frame_overlays()
        self._status.showMessage(f"删除帧 {row + 1}")

    def _on_global_adjust(self):
        """Expand or shrink all frame boundaries by a uniform amount.

        连续点击「应用」为累加语义：每次在当前帧坐标基础上再偏移 px。
        成功应用后将本次 px / 方向写入 settings.json 作为下次默认值。
        """
        if not self._frames:
            return
        direction = self._adj_dir.currentText()
        px = self._adj_px.value()
        if px == 0:
            self._status.showMessage("调整量为 0，未做修改")
            return

        self._push_undo()
        for f in self._frames:
            old = dict(f)
            if direction in ("全部", "上"):
                f["top"] = max(0, f["top"] - px)
            if direction in ("全部", "下"):
                f["bottom"] = min(self._img_h, f["bottom"] + px)
            if direction in ("全部", "左"):
                f["left"] = max(0, f["left"] - px)
            if direction in ("全部", "右"):
                f["right"] = min(self._img_w, f["right"] + px)

            if f["bottom"] - f["top"] < MIN_FRAME_SIZE:
                if direction in ("全部", "下"):
                    f["bottom"] = min(self._img_h, f["top"] + MIN_FRAME_SIZE)
                else:
                    f["top"] = max(0, f["bottom"] - MIN_FRAME_SIZE)
            if f["right"] - f["left"] < MIN_FRAME_SIZE:
                if direction in ("全部", "右"):
                    f["right"] = min(self._img_w, f["left"] + MIN_FRAME_SIZE)
                else:
                    f["left"] = max(0, f["right"] - MIN_FRAME_SIZE)

            self._resize_quad(f, old)
            self._recalc_relative(f)

        self._update_frame_list()
        self._draw_frame_overlays()
        self._status.showMessage(f"全局调整: {direction} {px:+d}px（可 Ctrl+Z 撤销）")
        self._save_global_adjust_settings()
        self._record_tuning(direction, px)

    # ------------------------------------------------------------------ #
    # Global adjust defaults persistence
    # ------------------------------------------------------------------ #

    @staticmethod
    def _settings_file() -> Path:
        return Path.home() / ".negativecutter" / "settings.json"

    def _load_global_adjust_settings(self):
        """Restore last applied px / direction; fall back to defaults on any error."""
        try:
            data = json.loads(self._settings_file().read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            return
        if not isinstance(data, dict):
            return

        px = data.get("global_adjust_px", 0)
        if isinstance(px, bool) or not isinstance(px, (int, float)):
            px = 0
        px = max(self._adj_px.minimum(), min(self._adj_px.maximum(), int(px)))

        direction = data.get("global_adjust_direction", "全部")
        if direction not in _GLOBAL_ADJUST_DIRECTIONS:
            direction = "全部"

        self._adj_px.setValue(px)
        self._adj_dir.setCurrentText(direction)

    def _save_global_adjust_settings(self):
        """Persist current px / direction; degrade silently to a status hint on failure."""
        settings = {
            "global_adjust_px": int(self._adj_px.value()),
            "global_adjust_direction": self._adj_dir.currentText(),
        }
        path = self._settings_file()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(settings, indent=2, ensure_ascii=False), encoding="utf-8"
            )
        except OSError as e:
            self._status.showMessage(f"调整默认值保存失败: {e}")

    def _record_tuning(self, direction: str, px: int) -> None:
        """Persist global adjustment data for future detector tuning.

        Each record contains the image dimensions, scan orientation, frame
        count, and the direction / magnitude of the manual correction.
        Over time this creates a dataset that reveals systematic biases in
        the automatic detector (e.g. "left edge usually needs +20 px").
        """
        if not self._frames:
            return
        tuning_dir = Path.home() / ".negativecutter"
        tuning_dir.mkdir(parents=True, exist_ok=True)
        tuning_file = tuning_dir / "tuning.json"

        avg_w = sum(f["right"] - f["left"] for f in self._frames) / len(self._frames)
        avg_h = sum(f["bottom"] - f["top"] for f in self._frames) / len(self._frames)

        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "version": __version__,
            "image_width": self._img_w,
            "image_height": self._img_h,
            "is_horizontal": self._is_horizontal,
            "frame_count": len(self._frames),
            "direction": direction,
            "px": px,
            "avg_frame_width": round(avg_w, 2),
            "avg_frame_height": round(avg_h, 2),
        }

        data: dict = {"adjustments": []}
        if tuning_file.exists():
            try:
                data = json.loads(tuning_file.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                pass
        data["adjustments"].append(record)
        tuning_file.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    def _on_export_tuning(self) -> None:
        """Export the accumulated tuning data to a user-selected location."""
        tuning_file = Path.home() / ".negativecutter" / "tuning.json"
        if not tuning_file.exists():
            QMessageBox.information(self, "无调优数据", "尚未记录任何全局调整数据。")
            return
        default = str(Path.home() / "Desktop" / "negativecutter_tuning.json")
        path, _ = QFileDialog.getSaveFileName(self, "导出调优数据", default, "JSON (*.json)")
        if not path:
            return
        import shutil
        shutil.copy(str(tuning_file), path)
        self._status.showMessage(f"调优数据已导出: {path}")

    # ------------------------------------------------------------------ #
    # API server
    # ------------------------------------------------------------------ #

    def _on_start_api(self):
        if self._api_running:
            return
        from filmcrop.api import has_api, run_server

        if not has_api():
            QMessageBox.critical(
                self,
                "FastAPI 未安装",
                f"NegativeCutter v{__version__}\n\n"
                "无法启动 API 服务器。请安装依赖:\n\npip install fastapi uvicorn",
            )
            return

        import threading

        self._api_request_count = 0
        self._api_thread = threading.Thread(
            target=run_server, kwargs={"host": "127.0.0.1", "port": 8765}, daemon=True
        )
        self._api_thread.start()
        self._api_running = True
        self._act_start_api.setEnabled(False)
        self._act_stop_api.setEnabled(True)
        self._api_poll_timer.start(1000)
        self._status.showMessage("API 服务器已启动: http://127.0.0.1:8765  请求: 0")

    def _on_stop_api(self):
        if not self._api_running:
            return
        from filmcrop.api import stop_server

        stop_server()
        self._api_running = False
        self._api_poll_timer.stop()
        self._act_start_api.setEnabled(True)
        self._act_stop_api.setEnabled(False)
        self._status.showMessage(
            f"API 服务器已停止  总请求: {self._api_request_count}"
        )

    def _on_api_poll(self):
        if not self._api_running:
            return
        from filmcrop.api import get_request_count

        self._api_request_count = get_request_count()
        self._status.showMessage(
            f"API 服务器运行中: http://127.0.0.1:8765  请求: {self._api_request_count}"
        )

    # ------------------------------------------------------------------ #
    # Export
    # ------------------------------------------------------------------ #

    def _on_export_json(self):
        if not self._image_path or not self._frames:
            return
        from filmcrop.export import to_json
        default = str(Path(self._image_path).with_suffix(".negativecutter.json"))
        path, _ = QFileDialog.getSaveFileName(self, "导出 JSON 边车", default, "JSON (*.json)")
        if not path:
            return
        json_str = to_json(self._frames, self._img_w, self._img_h, debug=self._debug_info)
        Path(path).write_text(json_str, encoding="utf-8")
        self._status.showMessage(f"JSON 已保存: {path}")

    def _on_export_xmp(self):
        if not self._image_path or not self._frames:
            return
        from filmcrop.export import to_xmp
        default = str(Path(self._image_path).with_suffix(".negativecutter.xmp"))
        path, _ = QFileDialog.getSaveFileName(self, "导出 XMP 边车", default, "XMP (*.xmp)")
        if not path:
            return
        xmp_str = to_xmp(self._frames, self._img_w, self._img_h, Path(self._image_path).stem, self._crop_angle)
        Path(path).write_text(xmp_str, encoding="utf-8")
        self._status.showMessage(f"XMP 已保存: {path}")

    def closeEvent(self, event):
        self._cleanup_dng_tmp()
        if self._api_running:
            self._on_stop_api()
        event.accept()

    def _on_export_images(self):
        if not self._image_path or not self._frames:
            return

        instant_frames = [frame for frame in self._frames if frame.get("corners")]
        instant_photo_available = bool(instant_frames) and all(
            frame.get("photoBox") for frame in instant_frames
        )

        dialog = ExportDialog(
            self._image_path,
            self,
            default_format=getattr(self, "_source_fmt", "TIFF"),
            default_color_space=getattr(self, "_source_color_space", "sRGB"),
            default_jpeg_quality=getattr(self, "_source_jpeg_quality", 95),
            instant_count=len(instant_frames),
            instant_photo_available=instant_photo_available,
        )
        if instant_frames and dialog._instant_target_combo is not None:
            target = dialog._instant_target_combo
            target.setCurrentIndex(target.findData(instant_frames[0]["cropTarget"]))
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        opts = dialog.options()
        if instant_frames:
            self._border.setChecked(opts["crop_target"] == "card")
        from filmcrop.export import crop_and_save

        out_dir = opts["output_dir"]
        if not out_dir:
            return

        progress = QProgressDialog("正在导出裁切图像...", "取消", 0, len(self._frames), self)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.show()

        paths: list[str] = []

        def _on_frame(i: int, _path: str) -> None:
            progress.setValue(i - 1)
            progress.setLabelText(f"正在导出帧 {i}/{len(self._frames)}...")
            QApplication.processEvents()

        try:
            # For DNG/FFF we export from the decoded full-resolution temp TIFF;
            # Pillow cannot reliably crop the raw container at full bit depth.
            image_path = (
                self._dng_tmp_path
                if Path(self._image_path).suffix.lower() in (".dng", ".fff")
                else self._image_path
            )
            paths = crop_and_save(
                image_path,
                self._frames,
                out_dir,
                fmt=opts["format"],
                quality=opts["quality"],
                color_space=opts["color_space"],
                on_frame=_on_frame,
                is_cancelled=progress.wasCanceled,
                crop_target=opts.get("crop_target", "card"),
            )
        except Exception as e:
            import traceback

            from filmcrop import diagnostics

            code = diagnostics.classify_exception(e)
            diagnostics.record_error(code, str(e), context="export")
            self._show_error_dialog(
                "导出失败", code, f"图像导出失败: {e}", detail=traceback.format_exc()
            )

        progress.setValue(len(self._frames))
        if 0 < len(paths) < len(self._frames):
            self._status.showMessage(
                f"已取消：写出 {len(paths)}/{len(self._frames)} 张图像到 {out_dir}"
            )
        else:
            self._status.showMessage(f"已导出 {len(paths)} 张图像到 {out_dir}")

    # ------------------------------------------------------------------ #
    # Diagnostics / feedback
    # ------------------------------------------------------------------ #

    def _show_error_dialog(self, title: str, code: str, message: str, detail: str | None = None):
        """归类后的错误弹窗：错因 + 建议，traceback 收进详情，附诊断包导出入口。"""
        from negativecutter_core.errors import classify, category_label

        info = classify(code)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Critical)
        box.setWindowTitle(title)
        box.setText(
            f"NegativeCutter v{__version__}\n\n"
            f"错因: {category_label(info.category)} [{info.code}]\n"
            f"{message}\n\n"
            f"建议: {info.hint}"
        )
        if detail:
            box.setDetailedText(detail)
        feedback_btn = box.addButton("导出诊断包", QMessageBox.ButtonRole.ActionRole)
        box.addButton("关闭", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is feedback_btn:
            self._export_feedback()

    def _export_feedback(self):
        from filmcrop import diagnostics

        try:
            zip_path = diagnostics.export_feedback_zip()
        except Exception as e:
            QMessageBox.warning(self, "导出失败", f"诊断包导出失败: {e}")
            return
        self._status.showMessage(f"诊断包已导出: {zip_path}")
        QMessageBox.information(
            self, "诊断包已生成",
            f"诊断包已保存到:\n{zip_path}\n\n"
            "请将该文件发给作者。\n小红书：李冬天 SimplyWinter"
        )


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("NegativeCutter")
    app.setApplicationDisplayName("NegativeCutter")
    app.setWindowIcon(create_app_icon())

    from shared_ui import install_theme

    win = MainWindow()
    install_theme(app, win)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
