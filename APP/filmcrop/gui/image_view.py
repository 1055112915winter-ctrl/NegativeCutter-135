"""
NegativeCutter image viewer built on QGraphicsView + QGraphicsScene.
Fit, zoom, pan and edit source-coordinate overlays.
"""

from PyQt6.QtCore import Qt, QRectF, pyqtSignal, QTimer
from PyQt6.QtGui import QImage, QPixmap
from PyQt6.QtWidgets import (
    QGraphicsView,
    QGraphicsScene,
    QGraphicsPixmapItem,
    QGraphicsRectItem,
    QGraphicsTextItem,
    QGraphicsEllipseItem,
    QGraphicsItem,
)

import numpy as np
from PIL import Image

from filmcrop.gui.frame_item import DraggableFrameItem
from filmcrop.gui.theme import FOCUS, BTN_BRAND_TEXT

Image.MAX_IMAGE_PIXELS = None


def _normalize_16bit_array(arr: np.ndarray) -> Image.Image:
    arr = np.asarray(arr)
    if arr.ndim == 3 and arr.shape[2] >= 3:
        display = arr[:, :, :3]
        mode = "RGB"
    elif arr.ndim == 3 and arr.shape[2] == 1:
        display = arr[:, :, 0]
        mode = "L"
    elif arr.ndim == 2:
        display = arr
        mode = "L"
    else:
        raise ValueError(f"Unsupported image array shape: {arr.shape}")

    display = np.clip(display, 0, 65535).astype(np.float32)
    display = (display / 65535.0 * 255.0).astype(np.uint8)
    return Image.fromarray(display, mode=mode)


class ImageView(QGraphicsView):
    """Zoomable/pannable image canvas with draggable frame overlay support."""

    frame_selected = pyqtSignal(int)
    focus_changed = pyqtSignal(int)
    preview_requested = pyqtSignal(int)
    _focused_idx = -1

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setFrameShape(QGraphicsView.Shape.NoFrame)

        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)

        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._fit_timer = QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.timeout.connect(self._refit)

        self._pixmap_item = QGraphicsPixmapItem()
        self._scene.addItem(self._pixmap_item)

        self._zoom = 1.0
        self._min_zoom = 0.05
        self._max_zoom = 8.0

        self._frame_items: list[DraggableFrameItem] = []
        self._label_items: list[QGraphicsTextItem] = []
        self._selected_idx = -1
        self._on_frame_changed = None
        self._on_frame_released = None

        from PyQt6.QtWidgets import QPushButton

        self._zoom_in_btn = QPushButton("+", self)
        self._zoom_in_btn.setFixedSize(48, 48)
        self._zoom_in_btn.setToolTip("放大 (] / +)")
        self._zoom_in_btn.clicked.connect(self.zoom_in)

        self._zoom_out_btn = QPushButton("−", self)
        self._zoom_out_btn.setFixedSize(48, 48)
        self._zoom_out_btn.setToolTip("缩小 ([ / -)")
        self._zoom_out_btn.clicked.connect(self.zoom_out)

    def _refit(self):
        if self._zoom == 1 and not self._pixmap_item.pixmap().isNull():
            self.reset_zoom()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_timer.start(0)
        margin = 8
        self._zoom_out_btn.move(margin, self.height() - self._zoom_out_btn.height() - margin)
        self._zoom_in_btn.move(
            margin + self._zoom_out_btn.width() + 8,
            self.height() - self._zoom_in_btn.height() - margin,
        )

    # ------------------------------------------------------------------ #
    # Image loading
    # ------------------------------------------------------------------ #

    def load_image(self, path: str):
        """Load an image file and display it."""
        self.clear_overlays()
        with Image.open(path) as img:
            if img.mode in ("I;16", "I;16B", "I;16N", "I"):
                pil_img = _normalize_16bit_array(np.array(img))
            elif img.mode in ("RGB", "RGBA", "L"):
                pil_img = img.copy()
            else:
                pil_img = img.convert("RGB")

        qimg = self._pil_to_qimage(pil_img)
        pixmap = QPixmap.fromImage(qimg)
        self._pixmap_item.setPixmap(pixmap)
        self._scene.setSceneRect(QRectF(pixmap.rect()))
        self._zoom = 1.0
        self.resetTransform()
        self.fitInView(self._scene.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)

    def clear_image(self):
        """Clear the current image and all overlays."""
        self.clear_overlays()
        self._pixmap_item.setPixmap(QPixmap())
        self._scene.setSceneRect(QRectF())
        self._zoom = 1.0
        self.resetTransform()

    @staticmethod
    def _pil_to_qimage(img: Image.Image) -> QImage:
        data = img.tobytes() if img.mode == "L" else img.tobytes("raw", img.mode)
        bytes_per_line = img.width * ({"L": 1, "RGBA": 4, "RGB": 3}.get(img.mode, 3))
        fmt = {
            "L": QImage.Format.Format_Grayscale8,
            "RGBA": QImage.Format.Format_RGBA8888,
            "RGB": QImage.Format.Format_RGB888,
        }[img.mode]
        return QImage(data, img.width, img.height, bytes_per_line, fmt)

    # ------------------------------------------------------------------ #
    # Frame overlays
    # ------------------------------------------------------------------ #

    def set_frame_overlays(self, frames: list, selected_idx: int = 0,
                           on_frame_changed=None, on_frame_released=None):
        """Draw draggable rectangles for each frame boundary."""
        self.clear_overlays()
        self._selected_idx = selected_idx
        self._on_frame_changed = on_frame_changed
        self._on_frame_released = on_frame_released or on_frame_changed
        for i, frame in enumerate(frames):
            item = DraggableFrameItem(
                frame, i,
                on_changed=lambda f, idx=i: self._notify_frame_changed(idx),
                on_released=lambda f, previous, idx=i: self._notify_frame_released(idx, previous),
            )
            self._scene.addItem(item)
            item.set_view_scale(self.transform().m11())
            self._frame_items.append(item)

            label = QGraphicsTextItem(f"{i + 1:02}")
            label.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
            label.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            label.setPos(item.polygon()[0].x()+4, item.polygon()[0].y()+4)
            # Make labels more readable on dark background
            label.setZValue(10)
            self._scene.addItem(label)
            self._label_items.append(label)

        self.select_frame(selected_idx)

    def _notify_frame_changed(self, idx: int):
        point = self._frame_items[idx].polygon()[0]
        self._label_items[idx].setPos(point.x()+4, point.y()+4)
        if self._on_frame_changed:
            self._on_frame_changed(idx)

    def _notify_frame_released(self, idx: int, previous_frame: dict | None):
        if self._on_frame_released:
            self._on_frame_released(
                idx,
                released=True,
                previous_frame=previous_frame,
            )

    def clear_overlays(self):
        if self._focused_idx >= 0:
            self.focus_frame(-1)
        for item in self._frame_items:
            self._scene.removeItem(item)
        for item in self._label_items:
            self._scene.removeItem(item)
        self._frame_items.clear()
        self._label_items.clear()
        self._selected_idx = -1
        self._on_frame_changed = None
        self._on_frame_released = None

    def select_frame(self, idx: int):
        """Highlight the selected frame, dim others."""
        self._selected_idx = idx
        for i, item in enumerate(self._frame_items):
            item.set_highlighted(i == idx)
            label = self._label_items[i]
            bg = FOCUS if i == idx else "#303135"
            label.setHtml(f'<span style="color:{BTN_BRAND_TEXT};background:{bg}">&nbsp;{i+1:02}&nbsp;</span>')
            label.setZValue(11 if i == idx else 10)

    def update_frame_geometry(self, idx: int):
        """Refresh the rect and label for a single frame after external edit."""
        if 0 <= idx < len(self._frame_items):
            self._frame_items[idx]._update_rect()
            point = self._frame_items[idx].polygon()[0]
            self._label_items[idx].setPos(point.x()+4, point.y()+4)

    def _frame_at(self, event):
        for item in self.items(event.position().toPoint()):
            if isinstance(item, DraggableFrameItem):
                return self._frame_items.index(item)
        return -1

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            idx = self._frame_at(event)
            if idx >= 0 and idx != self._selected_idx:
                self.select_frame(idx)
                self.frame_selected.emit(idx)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        idx = self._frame_at(event)
        if idx >= 0 and event.button() == Qt.MouseButton.LeftButton:
            self.focus_frame(idx)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def focus_frame(self, idx):
        if not -1 <= idx < len(self._frame_items):
            return
        self._focused_idx = idx
        for i, item in enumerate(self._frame_items):
            item.setVisible(idx in (-1, i))
            self._label_items[i].setVisible(item.isVisible())
        if idx >= 0 and self._selected_idx != idx:
            self.select_frame(idx)
            self.frame_selected.emit(idx)
        self.reset_zoom()
        self.focus_changed.emit(idx)

    def _sync_scale(self):
        for item in self._frame_items:
            item.set_view_scale(self.transform().m11())

    # ------------------------------------------------------------------ #
    # Zoom
    # ------------------------------------------------------------------ #

    def _apply_zoom_factor(self, factor: float):
        new_zoom = self._zoom * factor
        if new_zoom < self._min_zoom:
            new_zoom = self._min_zoom
        elif new_zoom > self._max_zoom:
            new_zoom = self._max_zoom
        if new_zoom != self._zoom:
            effective = new_zoom / self._zoom
            self._zoom = new_zoom
            self.scale(effective, effective)
            self._sync_scale()

    def zoom_in(self):
        self._apply_zoom_factor(1.25)

    def zoom_out(self):
        self._apply_zoom_factor(1 / 1.25)

    def keyPressEvent(self, event):
        key = event.key()
        if key == Qt.Key.Key_Escape:
            if any(item.cancel_drag() for item in self._frame_items):
                return
            if self._focused_idx >= 0:
                self.focus_frame(-1)
                return
        if key == Qt.Key.Key_Space and 0 <= self._selected_idx < len(self._frame_items):
            if not event.isAutoRepeat():
                self.preview_requested.emit(self._selected_idx)
            return
        if self._focused_idx >= 0 and key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            step = 1 if key == Qt.Key.Key_Right else -1
            self.focus_frame((self._focused_idx + step) % len(self._frame_items))
            return
        if event.key() == Qt.Key.Key_BracketRight:
            self.zoom_in()
        elif event.key() == Qt.Key.Key_BracketLeft:
            self.zoom_out()
        elif event.key() == Qt.Key.Key_Minus or event.key() == Qt.Key.Key_Underscore:
            self.zoom_out()
        elif event.key() == Qt.Key.Key_Equal or event.key() == Qt.Key.Key_Plus:
            self.zoom_in()
        else:
            super().keyPressEvent(event)

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #

    def image_size(self) -> tuple:
        pm = self._pixmap_item.pixmap()
        if pm.isNull():
            return 0, 0
        return pm.width(), pm.height()

    def reset_zoom(self):
        self._zoom = 1.0
        self.resetTransform()
        rect = self._scene.sceneRect()
        if self._focused_idx >= 0:
            rect = self._frame_items[self._focused_idx].rect()
            margin = max(rect.width(), rect.height()) * .08
            rect = rect.adjusted(-margin, -margin, margin, margin)
        if rect.width() > 0 and rect.height() > 0:
            self.fitInView(rect, Qt.AspectRatioMode.KeepAspectRatio)
            self._sync_scale()
