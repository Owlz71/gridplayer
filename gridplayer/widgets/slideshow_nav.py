"""Floating left/right edge triangle arrow buttons for Slideshow Mode.

Shown only while Slideshow Mode is active, vertically centered along the left
and right edges of the player window (inset past the borderless resize margin).
"""

from __future__ import annotations

from PyQt6.QtCore import QPoint, QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PyQt6.QtWidgets import QWidget

from gridplayer.params import env
from gridplayer.utils.qt import translate

_BTN_WIDTH = 34
_BTN_HEIGHT = 60
_EDGE_MARGIN = 12


class SlideshowNavButton(QWidget):
    """Translucent Liquid Glass edge button with a left or right triangle arrow."""

    clicked = pyqtSignal()

    def __init__(self, direction: str, parent=None):
        super().__init__(
            parent,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        if direction not in ("left", "right"):
            raise ValueError(f"Unsupported direction: {direction}")

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setMouseTracking(True)
        self.setFixedSize(_BTN_WIDTH, _BTN_HEIGHT)

        self._direction = direction
        self._enabled = True
        self._hovered = False
        self._pressed = False

        self.setToolTip(
            translate("Slideshow", "Previous Slide")
            if direction == "left"
            else translate("Slideshow", "Next Slide")
        )

    @property
    def direction(self) -> str:
        return self._direction

    @property
    def is_nav_enabled(self) -> bool:
        return self._enabled

    def set_nav_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if self._enabled == enabled:
            return
        self._enabled = enabled
        if not enabled:
            self._hovered = False
            self._pressed = False
            self.setCursor(Qt.CursorShape.ArrowCursor)
        self.update()

    def reposition(self) -> None:
        anchor = self.parentWidget()
        if anchor is None:
            return

        window = anchor.window()
        top_left = window.mapToGlobal(QPoint(0, 0))
        y = top_left.y() + (window.height() - self.height()) // 2
        if self._direction == "left":
            x = top_left.x() + _EDGE_MARGIN
        else:
            x = top_left.x() + window.width() - self.width() - _EDGE_MARGIN
        target = QPoint(max(x, top_left.x()), max(y, top_left.y()))
        if self.pos() != target:
            self.move(target)

    def show_over_parent(self) -> None:
        self.reposition()
        if not self.isVisible():
            if env.IS_MACOS:
                from gridplayer.utils.macos_window import without_window_animation

                without_window_animation(self)
            self.show()
            self.raise_()

    def hide_button(self) -> None:
        self._hovered = False
        self._pressed = False
        self.setCursor(Qt.CursorShape.ArrowCursor)
        if self.isVisible():
            self.hide()

    def enterEvent(self, event):
        if self._enabled:
            self._hovered = True
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        if self._hovered or self._pressed:
            self._hovered = False
            self._pressed = False
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._enabled:
            self._pressed = True
            self.update()
            event.accept()
            return
        event.ignore()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            event.ignore()
            return

        was_pressed = self._pressed
        self._pressed = False
        self.update()

        if (
            was_pressed
            and self._enabled
            and self.rect().contains(event.position().toPoint())
        ):
            self.clicked.emit()

        event.accept()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        body = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        radius = body.width() / 2.0

        pill = QPainterPath()
        pill.addRoundedRect(body, radius, radius)

        if not self._enabled:
            bg_alpha_top, bg_alpha_bot = 68, 78
            rim_alpha = 26
            sheen_alpha = 12
            tri_alpha = 64
        elif self._pressed:
            bg_alpha_top, bg_alpha_bot = 220, 232
            rim_alpha = 110
            sheen_alpha = 52
            tri_alpha = 255
        elif self._hovered:
            bg_alpha_top, bg_alpha_bot = 196, 212
            rim_alpha = 82
            sheen_alpha = 44
            tri_alpha = 248
        else:
            bg_alpha_top, bg_alpha_bot = 112, 128
            rim_alpha = 44
            sheen_alpha = 22
            tri_alpha = 165

        fill = QLinearGradient(body.topLeft(), body.bottomLeft())
        fill.setColorAt(0.0, QColor(32, 34, 44, bg_alpha_top))
        fill.setColorAt(1.0, QColor(14, 15, 20, bg_alpha_bot))
        painter.fillPath(pill, fill)

        sheen = QLinearGradient(body.topLeft(), body.bottomLeft())
        sheen.setColorAt(0.0, QColor(255, 255, 255, sheen_alpha))
        sheen.setColorAt(0.55, QColor(255, 255, 255, 0))
        painter.fillPath(pill, sheen)

        painter.setPen(QPen(QColor(255, 255, 255, rim_alpha), 1.0))
        painter.drawPath(pill)

        # Crisp filled triangle arrow pointing left or right
        cx = body.center().x()
        cy = body.center().y()
        half_w = 5.0
        half_h = 7.2

        tri = QPainterPath()
        if self._direction == "left":
            tri.moveTo(QPointF(cx - half_w - 0.5, cy))
            tri.lineTo(QPointF(cx + half_w - 0.5, cy - half_h))
            tri.lineTo(QPointF(cx + half_w - 0.5, cy + half_h))
        else:
            tri.moveTo(QPointF(cx + half_w + 0.5, cy))
            tri.lineTo(QPointF(cx - half_w + 0.5, cy - half_h))
            tri.lineTo(QPointF(cx - half_w + 0.5, cy + half_h))
        tri.closeSubpath()

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(246, 248, 252, tri_alpha))
        painter.drawPath(tri)


_PIN_BTN_SIZE = 38
_PIN_RIGHT_MARGIN = 14
# Sit clearly above the bottom video overlay bar (10px margin + 23px bar height)
_PIN_BOTTOM_MARGIN = 52


class SlideshowPinButton(QWidget):
    """Floating bottom-right button showing whether slideshow is pinned or auto-switching."""

    clicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(
            parent,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setMouseTracking(True)
        self.setFixedSize(_PIN_BTN_SIZE, _PIN_BTN_SIZE)

        self._is_pinned = False
        self._hovered = False
        self._pressed = False
        self._update_tooltip()

    @property
    def is_pinned(self) -> bool:
        return self._is_pinned

    def set_pinned(self, is_pinned: bool) -> None:
        is_pinned = bool(is_pinned)
        if self._is_pinned == is_pinned:
            return
        self._is_pinned = is_pinned
        self._update_tooltip()
        self.update()

    def _update_tooltip(self) -> None:
        if self._is_pinned:
            self.setToolTip(
                translate("Slideshow", "Pinned — Click to resume auto-switch (Alt+F)")
            )
        else:
            self.setToolTip(
                translate(
                    "Slideshow", "Auto-switching — Click to pin current slide (Alt+F)"
                )
            )

    def reposition(self) -> None:
        anchor = self.parentWidget()
        if anchor is None:
            return

        window = anchor.window()
        top_left = window.mapToGlobal(QPoint(0, 0))
        x = top_left.x() + window.width() - self.width() - _PIN_RIGHT_MARGIN
        y = top_left.y() + window.height() - self.height() - _PIN_BOTTOM_MARGIN
        target = QPoint(max(x, top_left.x()), max(y, top_left.y()))
        if self.pos() != target:
            self.move(target)

    def show_over_parent(self, is_pinned: bool) -> None:
        self.set_pinned(is_pinned)
        self.reposition()
        if not self.isVisible():
            if env.IS_MACOS:
                from gridplayer.utils.macos_window import without_window_animation

                without_window_animation(self)
            self.show()
            self.raise_()

    def hide_button(self) -> None:
        self._hovered = False
        self._pressed = False
        self.setCursor(Qt.CursorShape.ArrowCursor)
        if self.isVisible():
            self.hide()

    def enterEvent(self, event):
        self._hovered = True
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        if self._hovered or self._pressed:
            self._hovered = False
            self._pressed = False
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self.update()
            event.accept()
            return
        event.ignore()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            event.ignore()
            return

        was_pressed = self._pressed
        self._pressed = False
        self.update()

        if was_pressed and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()

        event.accept()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        body = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        radius = body.width() / 2.0

        pill = QPainterPath()
        pill.addRoundedRect(body, radius, radius)

        if self._is_pinned:
            if self._pressed:
                bg_top, bg_bot = QColor(245, 178, 24, 232), QColor(210, 136, 14, 240)
                rim = QColor(255, 245, 200, 185)
            elif self._hovered:
                bg_top, bg_bot = QColor(245, 182, 32, 210), QColor(204, 136, 18, 220)
                rim = QColor(255, 240, 185, 155)
            else:
                bg_top, bg_bot = QColor(235, 170, 26, 178), QColor(186, 122, 16, 192)
                rim = QColor(255, 235, 165, 125)
            icon_alpha = 252
        else:
            if self._pressed:
                bg_top, bg_bot = QColor(42, 46, 58, 226), QColor(20, 22, 30, 236)
                rim = QColor(125, 190, 255, 145)
                icon_alpha = 252
            elif self._hovered:
                bg_top, bg_bot = QColor(36, 40, 52, 204), QColor(16, 18, 26, 218)
                rim = QColor(125, 190, 255, 115)
                icon_alpha = 242
            else:
                bg_top, bg_bot = QColor(28, 30, 40, 132), QColor(14, 15, 22, 148)
                rim = QColor(255, 255, 255, 58)
                icon_alpha = 188

        fill = QLinearGradient(body.topLeft(), body.bottomLeft())
        fill.setColorAt(0.0, bg_top)
        fill.setColorAt(1.0, bg_bot)
        painter.fillPath(pill, fill)

        sheen = QLinearGradient(body.topLeft(), body.bottomLeft())
        sheen.setColorAt(0.0, QColor(255, 255, 255, 44))
        sheen.setColorAt(0.55, QColor(255, 255, 255, 0))
        painter.fillPath(pill, sheen)

        painter.setPen(QPen(rim, 1.1))
        painter.drawPath(pill)

        # Pushpin icon: upright filled when pinned; tilted outline when auto-switching
        cx, cy = body.center().x(), body.center().y()
        painter.save()
        painter.translate(cx, cy)
        if not self._is_pinned:
            painter.rotate(35.0)

        pen = QPen(QColor(250, 252, 255, icon_alpha), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)

        head = QPainterPath()
        head.moveTo(-3.2, -5.8)
        head.lineTo(3.2, -5.8)
        head.lineTo(2.6, -2.0)
        head.lineTo(4.8, 1.0)
        head.lineTo(-4.8, 1.0)
        head.lineTo(-2.6, -2.0)
        head.closeSubpath()

        if self._is_pinned:
            painter.setBrush(QColor(250, 252, 255, icon_alpha))
        else:
            painter.setBrush(Qt.BrushStyle.NoBrush)

        painter.drawPath(head)
        painter.drawLine(QPointF(0.0, 1.0), QPointF(0.0, 6.4))
        painter.restore()
