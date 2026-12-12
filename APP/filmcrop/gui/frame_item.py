"""
Draggable frame boundary overlay for QGraphicsScene.
Dark-warm theme with corner handles and glow effects.
"""

from PyQt6.QtCore import Qt, QRectF, QPointF
from PyQt6.QtGui import QPen, QColor, QCursor, QPolygonF, QPainterPath, QPainterPathStroker
from PyQt6.QtWidgets import QGraphicsPolygonItem, QGraphicsItem

from filmcrop.gui.theme import FOCUS, BTN_BRAND_TEXT

_EDGE_TOLERANCE = 12.0
_HANDLE_SIZE = 8.0
MIN_FRAME_SIZE = 20  # shared with main_window.py via import


class DraggableFrameItem(QGraphicsPolygonItem):
    """A frame polygon with draggable edges and corner handles."""

    def __init__(self, frame: dict, color_idx: int, on_changed, on_released=None, parent=None):
        super().__init__(parent)
        self._frame = frame
        self._highlighted = False
        self._color = QColor(BTN_BRAND_TEXT)
        self._on_changed = on_changed
        self._on_released = on_released
        self._drag_edge = None
        self._drag_start_pos = None
        self._drag_start_values: dict[str, int] = {}
        self._drag_start_frame: dict | None = None

        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setAcceptHoverEvents(True)
        self._update_rect()
        self._update_pen()

    def rect(self):
        return self.polygon().boundingRect()

    def _update_rect(self):
        f = self._frame
        key = "photoBox" if f.get("cropTarget") == "photo" else "corners"
        points = f.get(key)
        self._quad_key = key if points and len(points) == 4 else None
        if self._quad_key:
            self.setPolygon(QPolygonF([QPointF(x, y) for x, y in points]))
        else:
            r = QRectF(f["left"], f["top"], f["right"]-f["left"], f["bottom"]-f["top"])
            self.setPolygon(QPolygonF([r.topLeft(), r.topRight(), r.bottomRight(), r.bottomLeft()]))

    _padding = 6.0

    def set_view_scale(self, scale):
        self.prepareGeometryChange()
        self._padding = 6 / max(scale, 1e-6)
        self.update()

    def boundingRect(self):
        d = self._padding
        return self.rect().adjusted(-d, -d, d, d)

    def shape(self):
        path = QPainterPath()
        path.addPolygon(self.polygon())
        path.closeSubpath()
        stroke = QPainterPathStroker()
        stroke.setWidth(2 * self._padding)
        return path.united(stroke.createStroke(path))

    def _quad_hit(self, pos, tol):
        points = self.polygon()
        for name, point in zip(("tl", "tr", "br", "bl"), points):
            if (point-pos).manhattanLength() <= tol:
                return name
        for i, name in enumerate(("top", "right", "bottom", "left")):
            v = points[(i+1)%4] - points[i]
            w = pos - points[i]
            t = QPointF.dotProduct(v, w) / max(1, QPointF.dotProduct(v, v))
            d = w - v * min(1, max(0, t))
            if QPointF.dotProduct(d, d) < tol**2:
                return name
        return "move" if self.contains(pos) else None

    def _update_pen(self, is_hovered=False):
        pen = QPen(self._color)
        pen.setWidth(3 if is_hovered else 2 if self._highlighted else 1)
        pen.setCosmetic(True)
        pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        self.setPen(pen)
        # Subtle fill when highlighted
        fill = QColor(self._color)
        fill.setAlpha(15 if is_hovered else 0)
        self.setBrush(fill)

    _CURSOR_MAP: dict[str | None, Qt.CursorShape] = {
        "top": Qt.CursorShape.SizeVerCursor,
        "bottom": Qt.CursorShape.SizeVerCursor,
        "left": Qt.CursorShape.SizeHorCursor,
        "right": Qt.CursorShape.SizeHorCursor,
        "tl": Qt.CursorShape.SizeFDiagCursor,
        "br": Qt.CursorShape.SizeFDiagCursor,
        "tr": Qt.CursorShape.SizeBDiagCursor,
        "bl": Qt.CursorShape.SizeBDiagCursor,
        "move": Qt.CursorShape.SizeAllCursor,
        None: Qt.CursorShape.ArrowCursor,
    }

    def _edge_at(self, pos: QPointF) -> str | None:
        """Return which edge or handle is near *pos*, or None."""
        rect = self.rect()
        # Event positions are expressed in image/scene units. Whole-roll scans
        # are commonly fitted at <5% scale, where a fixed 12 image-pixel hit
        # area becomes less than one physical screen pixel. Convert the desired
        # interaction sizes from viewport pixels back into item coordinates.
        view_scale = 1.0
        if self.scene() is not None and self.scene().views():
            view_scale = abs(float(self.scene().views()[0].transform().m11()))
        view_scale = max(view_scale, 1e-6)
        tol = _EDGE_TOLERANCE / view_scale
        if self._quad_key:
            return self._quad_hit(pos, min(tol, rect.width()/4, rect.height()/4))
        hs = (_HANDLE_SIZE / 2) / view_scale

        corners = [
            ("tl", rect.left(), rect.top()),
            ("tr", rect.right(), rect.top()),
            ("bl", rect.left(), rect.bottom()),
            ("br", rect.right(), rect.bottom()),
        ]
        for name, x, y in corners:
            if QRectF(x - hs, y - hs, 2*hs, 2*hs).contains(pos):
                return name

        edges = [
            ("top", abs(pos.y() - rect.top())),
            ("bottom", abs(pos.y() - rect.bottom())),
            ("left", abs(pos.x() - rect.left())),
            ("right", abs(pos.x() - rect.right())),
        ]
        return next((name for name, dist in edges if dist < tol), "move" if rect.contains(pos) else None)

    def _cursor_for(self, edge: str | None) -> Qt.CursorShape:
        return self._CURSOR_MAP.get(edge, Qt.CursorShape.ArrowCursor)

    # ------------------------------------------------------------------ #
    # Hover
    # ------------------------------------------------------------------ #

    def hoverMoveEvent(self, event):
        edge = self._edge_at(event.pos())
        self.setCursor(QCursor(self._cursor_for(edge)))
        self._update_pen(is_hovered=edge is not None)
        super().hoverMoveEvent(event)

    def hoverLeaveEvent(self, event):
        self.setCursor(QCursor(Qt.CursorShape.ArrowCursor))
        self._update_pen(is_hovered=False)
        super().hoverLeaveEvent(event)

    # ------------------------------------------------------------------ #
    # Drag
    # ------------------------------------------------------------------ #

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            edge = self._edge_at(event.pos())
            if edge:
                self._drag_edge = edge
                self._drag_start_pos = event.scenePos()
                self._drag_start_frame = dict(self._frame)
                self._drag_start_values = dict(self._frame)
                event.accept()
                return
        super().mousePressEvent(event)

    def cancel_drag(self):
        if not self._drag_edge:
            return False
        self._frame.clear()
        self._frame.update(self._drag_start_frame)
        self._drag_edge = self._drag_start_pos = self._drag_start_frame = None
        self._update_rect()
        if self._on_changed:
            self._on_changed(self._frame)
        return True

    def _move_quad(self, dx, dy):
        indices = {
            "tl": (0,), "tr": (1,), "br": (2,), "bl": (3,),
            "top": (0,1), "right": (1,2), "bottom": (2,3), "left": (3,0),
            "move": (0,1,2,3),
        }[self._drag_edge]
        points = [list(p) for p in self._drag_start_frame[self._quad_key]]
        if self.scene() is None:
            return
        bounds = self.scene().sceneRect()
        for axis, delta, limit in ((0, dx, bounds.width()), (1, dy, bounds.height())):
            values = [points[i][axis] for i in indices]
            offset = max(-min(values), min(delta, limit-max(values)))
            for i in indices:
                points[i][axis] += offset
        # Reject collapsed, concave or crossed quads.
        for i, (x, y) in enumerate(points):
            a, b = points[i-1]
            c, d = points[(i+1)%4]
            if (x-a)*(d-y) - (y-b)*(c-x) <= 0:
                return
        self._frame[self._quad_key] = points
        self._update_rect()
        if self._on_changed:
            self._on_changed(self._frame)

    def mouseMoveEvent(self, event):
        if not self._drag_edge:
            super().mouseMoveEvent(event)
            return

        delta = event.scenePos() - self._drag_start_pos
        dx, dy = int(delta.x()), int(delta.y())

        if self._quad_key:
            self._move_quad(round(delta.x()), round(delta.y()))
            event.accept()
            return

        if self._drag_edge == "move":
            start = self._drag_start_values
            if self.scene() is None:
                event.accept()
                return
            bounds = self.scene().sceneRect()
            dx = max(-start["left"], min(dx, int(bounds.width()) - start["right"]))
            dy = max(-start["top"], min(dy, int(bounds.height()) - start["bottom"]))
            self._frame.update(left=start["left"] + dx, right=start["right"] + dx,
                               top=start["top"] + dy, bottom=start["bottom"] + dy)
            self._update_rect()
            if self._on_changed:
                self._on_changed(self._frame)
            event.accept()
            return

        scene = self.scene()
        _EDGE_LIMITS = {
            "top": ("top", dy, 0, lambda: self._frame["bottom"] - MIN_FRAME_SIZE),
            "bottom": ("bottom", dy, lambda: self._frame["top"] + MIN_FRAME_SIZE, lambda: int(scene.sceneRect().height()) if scene is not None else None),
            "left": ("left", dx, 0, lambda: self._frame["right"] - MIN_FRAME_SIZE),
            "right": ("right", dx, lambda: self._frame["left"] + MIN_FRAME_SIZE, lambda: int(scene.sceneRect().width()) if scene is not None else None),
        }
        corner_map = {
            "tl": ("top", "left"),
            "tr": ("top", "right"),
            "bl": ("bottom", "left"),
            "br": ("bottom", "right"),
        }
        keys = corner_map.get(self._drag_edge, (self._drag_edge,))
        for key in keys:
            limits = _EDGE_LIMITS[key]
            _, delta_px, lo, hi = limits
            new_val = self._drag_start_values[key] + delta_px
            lo_val = lo() if callable(lo) else lo
            hi_val = hi() if callable(hi) else hi
            if hi_val is None:
                new_val = max(lo_val, new_val)
            else:
                new_val = max(lo_val, min(new_val, hi_val))
            self._frame[key] = new_val

        self._update_rect()
        if self._on_changed:
            self._on_changed(self._frame)
        event.accept()

    def mouseReleaseEvent(self, event):
        if self._drag_edge:
            previous_frame = self._drag_start_frame
            self._drag_edge = None
            self._drag_start_pos = None
            self._drag_start_frame = None
            if self._on_released and previous_frame != self._frame:
                self._on_released(self._frame, previous_frame)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    # ------------------------------------------------------------------ #
    # Selection
    # ------------------------------------------------------------------ #

    def set_highlighted(self, highlighted: bool):
        self._highlighted = highlighted
        self._color = QColor(FOCUS if highlighted else BTN_BRAND_TEXT)
        self._update_pen()
        self.update()

    def frame_data(self) -> dict:
        return self._frame

    # ------------------------------------------------------------------ #
    # Corner handles (painted on top)
    # ------------------------------------------------------------------ #

    def paint(self, painter, option, widget=None):
        super().paint(painter, option, widget)
        if not self._highlighted:
            return
        hs = _HANDLE_SIZE / max(abs(painter.worldTransform().m11()), 1e-6)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._color)
        for p in self.polygon():
            painter.drawRect(QRectF(p.x()-hs/2, p.y()-hs/2, hs, hs))
