"""Canvas for the dust viewer: image plus clickable spot / stripe markers."""

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QBrush, QColor, QImage, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QGraphicsEllipseItem, QGraphicsItem, QGraphicsRectItem, QGraphicsScene, QGraphicsView

from shared_ui.theme import CANVAS_BG, CANVAS_BG_LIGHT


class DustSpotItem(QGraphicsEllipseItem):
    """Clickable dust marker; constant screen size at any zoom."""

    _RADIUS = 7

    def __init__(self, index: int, x: float, y: float, on_toggle=None):
        r = self._RADIUS
        super().__init__(-r, -r, 2 * r, 2 * r)
        self.setPos(x, y)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        self.setZValue(20)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._index = index
        self._on_toggle = on_toggle
        self.set_excluded(False)

    def set_excluded(self, excluded: bool):
        color = QColor("#7a7a7a") if excluded else QColor("#ffb020")
        pen = QPen(color, 2)
        pen.setCosmetic(True)
        self.setPen(pen)
        fill = QColor(color)
        fill.setAlpha(40 if excluded else 90)
        self.setBrush(QBrush(fill))
        self.setToolTip("已排除（点击恢复）" if excluded else "尘点（点击排除）")

    def mousePressEvent(self, event):
        if self._on_toggle is not None:
            self._on_toggle(self._index)
        event.accept()


class StripeBandItem(QGraphicsRectItem):
    """Non-interactive stripe marker in image coordinates."""

    def __init__(self, band):
        width = max(1, int(band.width))
        height = max(1, int(band.height))
        super().__init__(
            float(band.x) - width / 2,
            float(band.y) - height / 2,
            float(width),
            float(height),
        )
        color = QColor("#35c8e8")
        pen = QPen(color, 1.5)
        pen.setCosmetic(True)
        self.setPen(pen)
        fill = QColor(color)
        fill.setAlpha(45)
        self.setBrush(QBrush(fill))
        self.setZValue(15)
        self.setToolTip(f"竖条纹 · {width} × {height} px")


class DustCanvas(QGraphicsView):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.set_background_dark(True)
        self.setRenderHints(QPainter.RenderHint.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setFrameShape(QGraphicsView.Shape.NoFrame)
        self._pixmap_item = None
        self._dust_items = []
        self._stripe_items = []
        self._image_size = (0, 0)

    def set_background_dark(self, dark: bool):
        self.setBackgroundBrush(QBrush(QColor(CANVAS_BG if dark else CANVAS_BG_LIGHT)))

    def image_size(self) -> tuple[int, int]:
        return self._image_size

    def show_layers(self, repaired, marks):
        self._pixmap_item.setPixmap(self._after if repaired else self._before)
        for item in self._dust_items + self._stripe_items:
            item.setVisible(marks and not repaired)

    def display_image(self, array):
        import numpy as np

        arr = np.asarray(array)
        if arr.dtype != np.uint8:
            peak = self._peak
            arr = (arr.astype(np.float32) / (peak or 1.0) * 255.0).clip(0, 255).astype(np.uint8)
        if arr.ndim == 2:
            height, width = arr.shape
            image = QImage(arr.data, width, height, width, QImage.Format.Format_Grayscale8)
        else:
            height, width, _ = arr.shape
            rgba = np.ascontiguousarray(arr[:, :, :3])
            image = QImage(rgba.data, width, height, width * 3, QImage.Format.Format_RGB888)
        return image.copy()

    def set_image(self, array) -> None:
        self._peak = float(array.max())
        self._before = QPixmap.fromImage(self.display_image(array))
        self._after = None
        self._scene.clear()
        self._dust_items = []
        self._stripe_items = []
        self._pixmap_item = self._scene.addPixmap(self._before)
        width, height = self._before.width(), self._before.height()
        self._image_size = (width, height)
        self._scene.setSceneRect(0, 0, width, height)
        self.reset_zoom()

    def clear_image(self) -> None:
        self._scene.clear()
        self._pixmap_item = None
        self._dust_items = []
        self._stripe_items = []
        self._image_size = (0, 0)

    def reset_zoom(self) -> None:
        if self._pixmap_item is None:
            return
        self.fitInView(self._pixmap_item, Qt.AspectRatioMode.KeepAspectRatio)

    def set_dust_spots(self, spots, excluded=(), on_toggle=None) -> None:
        self.clear_dust_spots()
        excluded = set(excluded)
        for index, spot in enumerate(spots):
            item = DustSpotItem(index, spot.x, spot.y, on_toggle=on_toggle)
            item.set_excluded(index in excluded)
            self._scene.addItem(item)
            self._dust_items.append(item)

    def set_spot_excluded(self, index: int, excluded: bool) -> None:
        if 0 <= index < len(self._dust_items):
            self._dust_items[index].set_excluded(excluded)

    def clear_dust_spots(self) -> None:
        for item in self._dust_items:
            self._scene.removeItem(item)
        self._dust_items = []

    def set_stripe_bands(self, bands) -> None:
        self.clear_stripe_bands()
        for band in bands:
            item = StripeBandItem(band)
            self._scene.addItem(item)
            self._stripe_items.append(item)

    def clear_stripe_bands(self) -> None:
        for item in self._stripe_items:
            self._scene.removeItem(item)
        self._stripe_items = []

    def wheelEvent(self, event):
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        self.scale(factor, factor)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._pixmap_item is not None and self.transform().m11() <= self._fit_scale() * 1.01:
            self.reset_zoom()

    def _fit_scale(self) -> float:
        if self._pixmap_item is None or not self._image_size[0]:
            return 1.0
        viewport = self.viewport().size()
        return min(viewport.width() / self._image_size[0], viewport.height() / self._image_size[1])
