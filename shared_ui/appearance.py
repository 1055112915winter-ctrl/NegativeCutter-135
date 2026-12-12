"""Live appearance preferences shared by both desktop tools."""

import sys
from math import hypot, sin, pi
from pathlib import Path

from PyQt6 import sip

from PyQt6.QtCore import QObject, QEvent, QRectF, QPointF, Qt, QSettings, QVariantAnimation, QEasingCurve
from PyQt6.QtGui import QActionGroup, QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (QPushButton, QAbstractSpinBox, QCheckBox, QStyle,
                             QStyleOptionButton)

from .style_sheet import build_stylesheet


class Appearance(QObject):
    def __init__(self, app, window, settings):
        super().__init__(window)
        self.app = app
        self.settings = settings if settings is not None else QSettings("NegativeCutter", "Appearance")
        self.animations = {}
        self.effects = {}
        self.waves = {}
        self.actions = {}
        self.menu = window.menuBar().addMenu("外观")
        self.group = QActionGroup(self)
        for key, title in (("system", "跟随系统"), ("light", "浅色"), ("dark", "深色")):
            action = self.menu.addAction(title)
            action.setCheckable(True)
            self.group.addAction(action)
            action.triggered.connect(lambda checked, mode=key: self.set_mode(mode))
            self.actions[key] = action
        self.menu.addSeparator()
        self.reduce_action = self.menu.addAction("减少动态效果")
        self.reduce_action.setCheckable(True)
        self.reduce_action.setChecked(self.settings.value("reduceMotion", False, type=bool))
        self.reduce_action.toggled.connect(self.set_reduced)
        mode = self.settings.value("appearance", "system")
        self.mode = mode if mode in self.actions else "system"
        self.actions[self.mode].setChecked(True)
        self.accessibility = None
        if sys.platform == "darwin":
            self.accessibility = QSettings(
                str(Path.home() / "Library/Preferences/com.apple.universalaccess.plist"),
                QSettings.Format.NativeFormat,
            )
        self.sync()
        app.styleHints().colorSchemeChanged.connect(self.sync)
        app.installEventFilter(self)

    def system_reduced(self):
        return bool(self.accessibility and self.accessibility.value("reduceMotion", False, type=bool))

    @property
    def reduced(self):
        return self.reduce_action.isChecked() or self.system_reduced()

    def set_reduced(self, enabled):
        self.settings.setValue("reduceMotion", enabled)
        self.settings.sync()
        self.clear_animations()

    def set_mode(self, mode):
        self.actions[mode].setChecked(True)
        self.mode = mode
        self.settings.setValue("appearance", mode)
        self.settings.sync()
        self.sync()

    def sync(self, scheme=None):
        if scheme is None:
            scheme = self.app.styleHints().colorScheme()
        self.dark = self.mode == "dark" or (
            self.mode == "system" and scheme == Qt.ColorScheme.Dark
        )
        self.clear_animations()
        self.app.setStyleSheet(build_stylesheet(dark=self.dark))
        for canvas in self.parent().findChildren(object):
            setter = getattr(canvas, "set_background_dark", None)
            if callable(setter):
                setter(self.dark)

    def clear_animations(self):
        for group in (self.effects, self.waves):
            for button, animation in list(group.items()):
                if not sip.isdeleted(animation):
                    animation.stop()
                    animation.deleteLater()
                if not sip.isdeleted(button):
                    button.update()
            group.clear()
        for button, animation in list(self.animations.items()):
            if sip.isdeleted(button) or sip.isdeleted(animation):
                continue
            animation.stop()
            animation.deleteLater()
            button.setStyleSheet("")
        self.animations.clear()

    def animate(self, button, entering):
        primary = button.objectName() == "primary"
        base = ("#076adf" if self.dark else "#0066d9") if primary else (
            "#404246" if self.dark else "#ffffff"
        )
        hover = "#1677ee" if primary else ("#515359" if self.dark else "#dce7f6")
        start, end = (base, hover) if entering else (hover, base)
        old = self.animations.pop(button, None)
        if old:
            start = old.currentValue()
            old.stop()
            old.deleteLater()
        animation = QVariantAnimation(button)
        self.animations[button] = animation
        animation.setDuration(120)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        animation.setStartValue(QColor(start))
        animation.setEndValue(QColor(end))

        def finish():
            self.animations.pop(button, None)
            button.setStyleSheet("")
            animation.deleteLater()

        animation.valueChanged.connect(lambda color: button.setStyleSheet(
            "QPushButton:enabled:!pressed { background-color: " + color.name() + "; }"
        ))
        animation.finished.connect(finish)
        animation.start()

    def transition(self, button, group, duration, keys):
        previous = group.pop(button, None)
        if previous:
            previous.stop()
            previous.deleteLater()
        anim = QVariantAnimation(button)
        group[button] = anim
        anim.setDuration(duration)
        anim.setKeyValues(keys)
        anim.valueChanged.connect(button.update)

        def finish():
            group.pop(button, None)
            button.update()
            anim.deleteLater()

        anim.finished.connect(finish)
        anim.start()
        return anim

    def press(self, button):
        if self.reduced or not button.isVisible():
            return
        button._nc_held = True
        self.transition(button, self.effects, 80, [(0., 1.), (1., .96)])
        wave = self.transition(button, self.waves, 400, [(0., 0.), (1., 1.)])
        wave.origin = getattr(button, "_nc_origin", button.rect().center())
        wave.setEasingCurve(QEasingCurve.Type.OutCubic)

    def release(self, button):
        if button._nc_held:
            button._nc_held = False
            if not self.reduced and button.isVisible():
                self.transition(button, self.effects, 288, [
                    (0., .96), (.45, 1.035), (.76, .993), (1., 1.)
                ])

    def toggle(self, check, checked):
        if self.reduced or not check.isVisible():
            return
        old = self.effects.get(check)
        start = old.currentValue() if old else float(not checked)
        end = float(checked)
        if check.property("tick"):
            self.transition(check, self.effects, 180, [(0., start), (1., end)])
        else:
            delta = end - start
            self.transition(check, self.effects, 300, [
                (0., start), (.55, end + .08 * delta), (.8, end - .025 * delta), (1., end)
            ])

    def paint_button(self, button):
        option = QStyleOptionButton()
        button.initStyleOption(option)
        option.rect.setHeight(32)
        option.rect.moveTop((button.height() - 32) // 2)
        painter = QPainter(button)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        center = QRectF(button.rect()).center()
        motion = self.effects.get(button)
        scale = motion.currentValue() if motion else (.96 if button.isDown() and not self.reduced else 1.)
        painter.translate(center)
        painter.scale(scale, scale)
        painter.translate(-center)
        button.style().drawControl(QStyle.ControlElement.CE_PushButton, option, painter, button)
        wave = self.waves.get(button)
        if wave:
            face = QRectF(0, center.y() - 16, button.width(), 32)
            clip = QPainterPath()
            clip.addRoundedRect(face, 16, 16)
            painter.setClipPath(clip)
            progress = wave.currentValue()
            radius = hypot(button.width(), button.height()) * progress
            painter.setPen(Qt.PenStyle.NoPen)
            color = QColor("white" if self.dark or button.objectName() == "primary" else "#0066d9")
            color.setAlphaF(.26 * (1 - progress))
            painter.setBrush(color)
            painter.drawEllipse(QPointF(wave.origin), radius, radius)
        painter.end()

    def paint_check(self, check):
        option = QStyleOptionButton()
        check.initStyleOption(option)
        painter = QPainter(check)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        style = check.style()
        style.drawControl(QStyle.ControlElement.CE_CheckBox, option, painter, check)
        rect = style.subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, option, check)
        painter.translate(QRectF(rect).center())
        if not check.isEnabled():
            painter.setOpacity(.45)
        anim = self.effects.get(check)
        pos = anim.currentValue() if anim else float(check.isChecked())
        mix = min(1., max(0., pos))
        off = QColor("#777b84" if self.dark else "#777e89")
        on = QColor("#076adf" if self.dark else "#0066d9")
        painter.setBrush(QColor.fromRgbF(*[
            a + (b - a) * mix for a, b in zip(off.getRgbF()[:3], on.getRgbF()[:3])
        ]))
        painter.setPen(QPen(QColor("#339aff"), 2) if check.hasFocus() else Qt.PenStyle.NoPen)
        if check.property("tick"):
            painter.drawRoundedRect(QRectF(-12, -12, 24, 24), 8, 8)
            painter.setPen(QPen(QColor("white"), 2.5, Qt.PenStyle.SolidLine,
                                Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            if check.checkState() == Qt.CheckState.PartiallyChecked:
                painter.drawLine(-6, 0, 6, 0)
            elif mix:
                path = QPainterPath(QPointF(-6, 0))
                path.lineTo(-6 + 4 * min(1., mix * 3), 4 * min(1., mix * 3))
                if mix > 1 / 3:
                    path.lineTo(-2 + 8 * (mix * 1.5 - .5), 4 - 9 * (mix * 1.5 - .5))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(path)
        else:
            painter.drawRoundedRect(QRectF(-20, -12, 40, 24), 12, 12)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("white"))
            painter.drawEllipse(QPointF(-8 + 16 * pos, 0), 8 + 3 * sin(pi * mix), 8)
        painter.end()

    def eventFilter(self, widget, event):
        kind = event.type()
        if kind == QEvent.Type.Show and isinstance(widget, QAbstractSpinBox):
            if widget.window() is self.parent():
                widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if not isinstance(widget, (QPushButton, QCheckBox)) or widget.window() is not self.parent():
            return False
        if kind == QEvent.Type.Show and not getattr(widget, "_nc_motion", False):
            if widget.styleSheet() or type(widget) not in (QCheckBox, QPushButton):
                return False
            widget._nc_motion = True
            if isinstance(widget, QCheckBox):
                widget.setStyleSheet("QCheckBox::indicator { width:48px; height:48px; "
                                     "background:transparent; border:none; image:none; }")
                widget.toggled.connect(lambda value: self.toggle(widget, value))
            else:
                widget.setProperty("ncMotion", True)
                widget.style().unpolish(widget)
                widget.style().polish(widget)
                widget.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
                widget._nc_held = False
                widget.pressed.connect(lambda: self.press(widget))
                widget.released.connect(lambda: self.release(widget))
        if not getattr(widget, "_nc_motion", False):
            return False
        if isinstance(widget, QCheckBox):
            if kind == QEvent.Type.Paint:
                self.paint_check(widget)
                return True
            return False
        # The control paints its own inset face. Keep the surrounding hit area clear.
        if kind == QEvent.Type.StyleChange:
            widget.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        if kind == QEvent.Type.MouseButtonPress:
            widget._nc_origin = event.position().toPoint()
        elif kind == QEvent.Type.KeyPress:
            widget._nc_origin = widget.rect().center()
        elif kind == QEvent.Type.Paint:
            self.paint_button(widget)
            return True
        elif kind in (QEvent.Type.Enter, QEvent.Type.Leave):
            if widget.isEnabled() and not self.reduced:
                self.animate(widget, kind == QEvent.Type.Enter)
        return False
