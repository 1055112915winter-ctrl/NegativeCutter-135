"""Floating filmstrip bar pinned to the canvas bottom edge."""

from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtWidgets import QWidget


class FilmstripOverlay(QWidget):
    """Hosts the frame list as a bottom overlay so the canvas keeps its full area."""

    MARGIN = 12

    def __init__(self, bar, canvas):
        super().__init__(canvas.viewport())
        self._bar = bar
        self._canvas = canvas
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        self.setWindowFlags(
            Qt.WindowType.Widget
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setFixedHeight(bar.height() + 16)
        self._canvas.installEventFilter(self)
        bar.installEventFilter(self)
        self.sync()

    def set_bar_visible(self, visible):
        self._bar.setVisible(visible)
        self.setVisible(visible)
        if visible:
            self.sync()
            self.raise_()

    def sync(self):
        viewport = self._canvas.viewport()
        width = max(0, viewport.width() - 2 * self.MARGIN)
        self._bar.setFixedWidth(width)
        self.setGeometry(
            self.MARGIN,
            max(0, viewport.height() - self.height() - self.MARGIN),
            width,
            self.height(),
        )
        self._bar.setGeometry(0, 8, width, self._bar.height())
        self.raise_()

    def eventFilter(self, obj, event):
        if obj is self._canvas and event.type() in (
            QEvent.Type.Resize,
            QEvent.Type.Show,
        ):
            if self._bar.isVisible():
                self.setVisible(True)
                self.sync()
        elif obj is self._bar and event.type() == QEvent.Type.Hide:
            self.setVisible(False)
        return super().eventFilter(obj, event)
