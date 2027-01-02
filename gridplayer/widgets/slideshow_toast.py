"""Brief floating glass pill announcing slideshow pin/unpin state changes."""

from __future__ import annotations

from PyQt6.QtCore import QPoint, QRectF, Qt, QTimer
from PyQt6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PyQt6.QtWidgets import QWidget

from gridplayer.params import env

_VISIBLE_MS = 1600
_HEIGHT = 42
_PAD_X = 20
_DOT_SIZE = 8
_DOT_GAP = 10
_BOTTOM_MARGIN = 96


class SlideshowToast(QWidget):
    """Non-interactive glass status pill shown briefly over the player."""

    def __init__(self, parent=None):
        super().__init__(
            parent,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)

        self._text = ""
        self._accent = QColor(96, 165, 250, 240)

        self._font = QFont(self.font())
        self._font.setPointSizeF(max(self._font.pointSizeF(), 9.0) + 1.0)
        self._font.setBold(True)

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(_VISIBLE_MS)
        self._hide_timer.timeout.connect(self.hide)

    def flash(self, text: str, *, is_pinned: bool = False) -> None:
        self._text = text
        self._accent = (
            QColor(251, 191, 36, 245) if is_pinned else QColor(96, 165, 250, 240)
        )

        text_w = QFontMetrics(self._font).horizontalAdvance(text)
        width = int(_PAD_X * 2 + _DOT_SIZE + _DOT_GAP + text_w + 4)
        self.resize(width, _HEIGHT)
        self._place()

        if not self.isVisible():
            if env.IS_MACOS:
                from gridplayer.utils.macos_window import without_window_animation

                without_window_animation(self)
            self.show()

        self.raise_()
        self.update()
        self._hide_timer.start()

    def dismiss(self) -> None:
        self._hide_timer.stop()
        if self.isVisible():
            self.hide()

    def _place(self) -> None:
        anchor = self.parentWidget()
        if anchor is None:
            return
        window = anchor.window()
        top_left = window.mapToGlobal(QPoint(0, 0))
        x = top_left.x() + (window.width() - self.width()) // 2
        y = top_left.y() + window.height() - self.height() - _BOTTOM_MARGIN
        self.move(x, max(y, top_left.y()))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        body = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        radius = body.height() / 2.0

        path = QPainterPath()
        path.addRoundedRect(body, radius, radius)

        fill = QLinearGradient(body.topLeft(), body.bottomLeft())
        fill.setColorAt(0.0, QColor(36, 38, 48, 224))
        fill.setColorAt(1.0, QColor(18, 19, 26, 228))
        painter.fillPath(path, fill)

        sheen = QLinearGradient(body.topLeft(), body.bottomLeft())
        sheen.setColorAt(0.0, QColor(255, 255, 255, 42))
        sheen.setColorAt(0.5, QColor(255, 255, 255, 0))
        painter.fillPath(path, sheen)

        painter.setPen(QPen(QColor(255, 255, 255, 68), 1.0))
        painter.drawPath(path)

        dot_y = (_HEIGHT - _DOT_SIZE) / 2.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._accent)
        painter.drawEllipse(QRectF(_PAD_X, dot_y, _DOT_SIZE, _DOT_SIZE))

        text_x = _PAD_X + _DOT_SIZE + _DOT_GAP
        painter.setPen(QColor(246, 248, 252, 242))
        painter.setFont(self._font)
        painter.drawText(
            QRectF(text_x, 0, self.width() - text_x - _PAD_X, _HEIGHT),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._text,
        )
