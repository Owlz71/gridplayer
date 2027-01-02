"""Minimalist Liquid Glass window controls (minimize / maximize / close) that
reveal smoothly when the pointer slides into the top-right corner of the player.
"""

from __future__ import annotations

from PyQt6.QtCore import (
    QEasingCurve,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRectF,
    Qt,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PyQt6.QtWidgets import QWidget

from gridplayer.params import env
from gridplayer.utils.qt import translate

_PILL_WIDTH_5 = 166
_PILL_WIDTH_6 = 198
_PILL_HEIGHT = 28
_PILL_PAD_X = 3
_PILL_PAD_Y = 3
_BTN_GAP = 2

_TOP_MARGIN = 4
_RIGHT_MARGIN = 4

_FADE_IN_MS = 110
_FADE_OUT_MS = 140

_BUTTON_ORDER_5 = ("auto_slideshow", "slideshow", "minimize", "maximize", "close")
_BUTTON_ORDER_6 = (
    "auto_slideshow",
    "slideshow",
    "stay_on_top",
    "minimize",
    "maximize",
    "close",
)


class WindowControlsOverlay(QWidget):
    """Floating top-right window caption pill, hidden until hovered."""

    auto_slideshow_clicked = pyqtSignal()
    slideshow_clicked = pyqtSignal()
    stay_on_top_clicked = pyqtSignal()
    minimize_clicked = pyqtSignal()
    maximize_clicked = pyqtSignal()
    close_clicked = pyqtSignal()
    pointer_entered = pyqtSignal()
    pointer_left = pyqtSignal()

    def __init__(self, parent=None, *, show_stay_on_top: bool = True):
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

        self._show_stay_on_top = bool(show_stay_on_top)
        button_order = _BUTTON_ORDER_6 if self._show_stay_on_top else _BUTTON_ORDER_5
        pill_width = _PILL_WIDTH_6 if self._show_stay_on_top else _PILL_WIDTH_5
        self.setFixedSize(pill_width, _PILL_HEIGHT)

        self._hovered: str | None = None
        self._pressed: str | None = None
        self._is_maximized = False
        self._is_stay_on_top = False
        self._is_auto_slideshow = False
        self._auto_slideshow_status = ""
        self._is_slideshow = False
        self._is_slideshow_pinned = False
        self._is_concealing = False

        self._button_rects = self._compute_button_rects(button_order, pill_width)

        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.finished.connect(self._on_fade_finished)

    @staticmethod
    def _compute_button_rects(
        button_order: tuple[str, ...], pill_width: int
    ) -> dict[str, QRectF]:
        count = len(button_order)
        inner_w = pill_width - 2 * _PILL_PAD_X - _BTN_GAP * (count - 1)
        btn_w = inner_w / count
        btn_h = _PILL_HEIGHT - 2 * _PILL_PAD_Y
        rects: dict[str, QRectF] = {}
        x = float(_PILL_PAD_X)
        for name in button_order:
            rects[name] = QRectF(x, _PILL_PAD_Y, btn_w, btn_h)
            x += btn_w + _BTN_GAP
        return rects

    @property
    def is_auto_slideshow_state(self) -> bool:
        return self._is_auto_slideshow

    def set_auto_slideshow_state(
        self, is_enabled: bool, status_text: str = ""
    ) -> None:
        is_enabled = bool(is_enabled)
        status_text = status_text if is_enabled else ""
        if (
            self._is_auto_slideshow == is_enabled
            and self._auto_slideshow_status == status_text
        ):
            return
        self._is_auto_slideshow = is_enabled
        self._auto_slideshow_status = status_text
        if self._hovered == "auto_slideshow":
            self._update_tooltip("auto_slideshow")
        self.update()

    @property
    def is_slideshow_state(self) -> bool:
        return self._is_slideshow

    @property
    def is_slideshow_pinned_state(self) -> bool:
        return self._is_slideshow_pinned

    def set_slideshow_state(self, is_slideshow: bool, is_pinned: bool = False) -> None:
        is_slideshow = bool(is_slideshow)
        is_pinned = bool(is_pinned) and is_slideshow
        if (
            self._is_slideshow == is_slideshow
            and self._is_slideshow_pinned == is_pinned
        ):
            return
        self._is_slideshow = is_slideshow
        self._is_slideshow_pinned = is_pinned
        if self._hovered == "slideshow":
            self._update_tooltip("slideshow")
        self.update()

    @property
    def is_stay_on_top_state(self) -> bool:
        return self._is_stay_on_top

    def set_stay_on_top_state(self, is_stay_on_top: bool) -> None:
        is_stay_on_top = bool(is_stay_on_top)
        if self._is_stay_on_top == is_stay_on_top:
            return
        self._is_stay_on_top = is_stay_on_top
        self.update()

    @property
    def is_maximized_state(self) -> bool:
        return self._is_maximized

    def set_maximized_state(self, is_maximized: bool) -> None:
        if self._is_maximized == is_maximized:
            return
        self._is_maximized = is_maximized
        self.update()

    def reposition(self) -> None:
        anchor = self.parentWidget()
        if anchor is None:
            return
        window = anchor.window()
        top_left = window.mapToGlobal(QPoint(0, 0))
        x = top_left.x() + window.width() - self.width() - _RIGHT_MARGIN
        y = top_left.y() + _TOP_MARGIN
        self.move(max(x, top_left.x()), y)

    def reveal(self) -> None:
        self.reposition()
        self._is_concealing = False

        if self.isVisible() and self.windowOpacity() >= 0.99:
            self.raise_()
            return

        if not self.isVisible():
            self.setWindowOpacity(0.0)
            if env.IS_MACOS:
                from gridplayer.utils.macos_window import without_window_animation

                without_window_animation(self)
            self.show()

        self.raise_()
        self._fade.stop()
        self._fade.setDuration(_FADE_IN_MS)
        self._fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade.setStartValue(self.windowOpacity())
        self._fade.setEndValue(1.0)
        self._fade.start()

    def conceal(self, *, immediate: bool = False) -> None:
        self._hovered = None
        self._pressed = None

        if immediate or not self.isVisible():
            self._fade.stop()
            self._is_concealing = False
            self.hide()
            return

        if self._is_concealing:
            return

        self._is_concealing = True
        self._fade.stop()
        self._fade.setDuration(_FADE_OUT_MS)
        self._fade.setEasingCurve(QEasingCurve.Type.InCubic)
        self._fade.setStartValue(self.windowOpacity())
        self._fade.setEndValue(0.0)
        self._fade.start()

    def contains_global(self, global_pos: QPoint) -> bool:
        if not self.isVisible():
            return False
        return self.rect().contains(self.mapFromGlobal(global_pos))

    def _on_fade_finished(self) -> None:
        if self._is_concealing:
            self._is_concealing = False
            self.hide()

    def _button_at(self, pos: QPointF) -> str | None:
        for name, rect in self._button_rects.items():
            if rect.contains(pos):
                return name
        return None

    def _update_tooltip(self, name: str | None) -> None:
        if name == "auto_slideshow":
            if self._is_auto_slideshow:
                if self._auto_slideshow_status:
                    self.setToolTip(
                        f"{translate('Window Controls', 'Random Slideshow On')}"
                        f" ({self._auto_slideshow_status}) (Alt+CapsLock)"
                    )
                else:
                    self.setToolTip(
                        translate(
                            "Window Controls", "Random Slideshow On (Alt+CapsLock)"
                        )
                    )
            else:
                self.setToolTip(
                    translate("Window Controls", "Random Slideshow (Alt+CapsLock)")
                )
        elif name == "slideshow":
            if self._is_slideshow_pinned:
                self.setToolTip(
                    translate("Window Controls", "Slideshow Mode (Pinned) (Alt+3)")
                )
            elif self._is_slideshow:
                self.setToolTip(
                    translate("Window Controls", "Exit Slideshow Mode (Alt+3)")
                )
            else:
                self.setToolTip(
                    translate("Window Controls", "Slideshow Mode (Alt+3)")
                )
        elif name == "stay_on_top":
            self.setToolTip(translate("Window Controls", "Stay on Top"))
        elif name == "minimize":
            self.setToolTip(translate("Window Controls", "Minimize"))
        elif name == "maximize":
            self.setToolTip(
                translate("Window Controls", "Restore")
                if self._is_maximized
                else translate("Window Controls", "Maximize")
            )
        elif name == "close":
            self.setToolTip(translate("Window Controls", "Close"))
        else:
            self.setToolTip("")

    def enterEvent(self, event):
        self.pointer_entered.emit()
        self._sync_hover(self.mapFromGlobal(QCursor.pos()).toPointF())
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = None
        self._pressed = None
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.update()
        self.pointer_left.emit()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event):
        self._sync_hover(event.position())
        event.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = self._button_at(event.position())
            self.update()
            event.accept()
            return
        event.ignore()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            event.ignore()
            return

        target = self._button_at(event.position())
        pressed = self._pressed
        self._pressed = None
        self.update()

        if target is not None and target == pressed:
            if target == "auto_slideshow":
                self.auto_slideshow_clicked.emit()
            elif target == "slideshow":
                self.slideshow_clicked.emit()
            elif target == "stay_on_top":
                self.stay_on_top_clicked.emit()
            elif target == "minimize":
                self.minimize_clicked.emit()
            elif target == "maximize":
                self.maximize_clicked.emit()
            elif target == "close":
                self.close_clicked.emit()

        event.accept()

    def _sync_hover(self, pos: QPointF) -> None:
        hit = self._button_at(pos)
        if hit != self._hovered:
            self._hovered = hit
            self._update_tooltip(hit)
            self.setCursor(
                Qt.CursorShape.PointingHandCursor
                if hit is not None
                else Qt.CursorShape.ArrowCursor
            )
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        body = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        radius = body.height() / 2.0

        pill = QPainterPath()
        pill.addRoundedRect(body, radius, radius)

        # Translucent smoked obsidian Liquid Glass surface
        fill = QLinearGradient(body.topLeft(), body.bottomLeft())
        fill.setColorAt(0.0, QColor(28, 30, 38, 198))
        fill.setColorAt(1.0, QColor(14, 15, 20, 212))
        painter.fillPath(pill, fill)

        # Subtle top specular glass sheen
        sheen = QLinearGradient(body.topLeft(), body.bottomLeft())
        sheen.setColorAt(0.0, QColor(255, 255, 255, 38))
        sheen.setColorAt(0.55, QColor(255, 255, 255, 0))
        painter.fillPath(pill, sheen)

        # Crisp 1px refractive glass rim
        painter.setPen(QPen(QColor(255, 255, 255, 56), 1.0))
        painter.drawPath(pill)

        for name, rect in self._button_rects.items():
            is_hovered = self._hovered == name
            is_pressed = self._pressed == name
            self._paint_button(painter, name, rect, is_hovered, is_pressed)

    def _paint_button(
        self,
        painter: QPainter,
        name: str,
        rect: QRectF,
        is_hovered: bool,
        is_pressed: bool,
    ) -> None:
        is_pinned = name == "stay_on_top" and self._is_stay_on_top
        is_auto_on = name == "auto_slideshow" and self._is_auto_slideshow
        is_slideshow_on = name == "slideshow" and self._is_slideshow
        is_slideshow_locked = is_slideshow_on and self._is_slideshow_pinned
        is_active = is_pinned or is_slideshow_on or is_auto_on
        if is_hovered or is_pressed or is_active:
            btn_path = QPainterPath()
            r = rect.height() / 2.0
            btn_path.addRoundedRect(rect, r, r)
            if name == "close":
                color = QColor(220, 52, 66, 240 if is_pressed else 218)
            elif is_auto_on:
                alpha = 160 if is_pressed else (128 if is_hovered else 92)
                color = QColor(52, 211, 153, alpha)
            elif is_slideshow_locked:
                alpha = 160 if is_pressed else (128 if is_hovered else 92)
                color = QColor(251, 191, 36, alpha)
            elif is_active:
                alpha = 152 if is_pressed else (120 if is_hovered else 84)
                color = QColor(96, 165, 250, alpha)
            else:
                color = QColor(255, 255, 255, 62 if is_pressed else 38)
            painter.fillPath(btn_path, color)

        icon_alpha = (
            250
            if (is_hovered or is_pressed or is_active)
            else (190 if name in ("stay_on_top", "slideshow", "auto_slideshow") else 208)
        )
        pen = QPen(QColor(246, 248, 252, icon_alpha), 1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        cx = rect.center().x()
        cy = rect.center().y()

        if name == "auto_slideshow":
            self._paint_auto_slideshow_icon(painter, cx, cy, is_auto_on, icon_alpha)
        elif name == "slideshow":
            self._paint_slideshow_icon(
                painter, cx, cy, is_slideshow_on, is_slideshow_locked, icon_alpha
            )
        elif name == "stay_on_top":
            self._paint_pin_icon(painter, cx, cy, is_pinned, icon_alpha)
        elif name == "minimize":
            painter.drawLine(QPointF(cx - 5.0, cy + 0.5), QPointF(cx + 5.0, cy + 0.5))
        elif name == "maximize":
            if self._is_maximized:
                # Minimalist overlapping double square for Restore
                front = QRectF(cx - 4.8, cy - 2.6, 7.2, 7.2)
                painter.drawRoundedRect(front, 1.4, 1.4)
                back = QPainterPath()
                back.moveTo(cx - 2.2, cy - 2.6)
                back.lineTo(cx - 2.2, cy - 4.6)
                back.lineTo(cx + 4.8, cy - 4.6)
                back.lineTo(cx + 4.8, cy + 2.2)
                back.lineTo(cx + 2.4, cy + 2.2)
                painter.drawPath(back)
            else:
                box = QRectF(cx - 4.75, cy - 4.75, 9.5, 9.5)
                painter.drawRoundedRect(box, 1.8, 1.8)
        elif name == "close":
            d = 4.3
            painter.drawLine(QPointF(cx - d, cy - d), QPointF(cx + d, cy + d))
            painter.drawLine(QPointF(cx + d, cy - d), QPointF(cx - d, cy + d))

    @staticmethod
    def _paint_pin_icon(
        painter: QPainter, cx: float, cy: float, is_pinned: bool, alpha: int
    ) -> None:
        painter.save()
        painter.translate(cx, cy)
        if not is_pinned:
            # Tilted outline pushpin when unpinned; upright filled pin when pinned
            painter.rotate(35.0)

        head = QPainterPath()
        head.moveTo(-2.6, -4.6)
        head.lineTo(2.6, -4.6)
        head.lineTo(2.1, -1.6)
        head.lineTo(3.8, 0.8)
        head.lineTo(-3.8, 0.8)
        head.lineTo(-2.1, -1.6)
        head.closeSubpath()

        if is_pinned:
            painter.setBrush(QColor(246, 248, 252, alpha))
        else:
            painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(head)
        painter.drawLine(QPointF(0.0, 0.8), QPointF(0.0, 5.2))
        painter.restore()

    @staticmethod
    def _paint_slideshow_icon(
        painter: QPainter,
        cx: float,
        cy: float,
        is_active: bool,
        is_locked: bool,
        alpha: int,
    ) -> None:
        painter.save()
        painter.translate(cx, cy)

        # Clean slide screen frame + subtle stand line
        screen = QRectF(-5.4, -4.5, 10.8, 7.6)
        painter.drawRoundedRect(screen, 1.6, 1.6)
        painter.drawLine(QPointF(-2.6, 4.7), QPointF(2.6, 4.7))

        if is_locked:
            # Two crisp bars inside frame to signal pinned/looping slide
            painter.drawLine(QPointF(-1.5, -2.2), QPointF(-1.5, 0.8))
            painter.drawLine(QPointF(1.5, -2.2), QPointF(1.5, 0.8))
        else:
            # Centered play triangle inside the frame
            tri = QPainterPath()
            tri.moveTo(-1.4, -2.4)
            tri.lineTo(2.4, -0.7)
            tri.lineTo(-1.4, 1.0)
            tri.closeSubpath()
            if is_active:
                painter.setBrush(QColor(246, 248, 252, alpha))
                painter.setPen(Qt.PenStyle.NoPen)
            painter.drawPath(tri)

        painter.restore()

    @staticmethod
    def _paint_auto_slideshow_icon(
        painter: QPainter,
        cx: float,
        cy: float,
        is_active: bool,
        alpha: int,
    ) -> None:
        painter.save()
        painter.translate(cx, cy)

        # Twin opposing cycle arcs representing alternating slideshow <-> grid view
        arc_rect = QRectF(-4.8, -4.8, 9.6, 9.6)
        painter.drawArc(arc_rect, 25 * 16, 130 * 16)
        painter.drawArc(arc_rect, 205 * 16, 130 * 16)

        # Top-right arrowhead (clockwise)
        painter.drawLine(QPointF(4.4, -2.0), QPointF(2.2, -2.3))
        painter.drawLine(QPointF(4.4, -2.0), QPointF(4.8, -4.2))

        # Bottom-left arrowhead (clockwise)
        painter.drawLine(QPointF(-4.4, 2.0), QPointF(-2.2, 2.3))
        painter.drawLine(QPointF(-4.4, 2.0), QPointF(-4.8, 4.2))

        if is_active:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(246, 248, 252, alpha))
            painter.drawEllipse(QPointF(0.0, 0.0), 1.7, 1.7)

        painter.restore()
