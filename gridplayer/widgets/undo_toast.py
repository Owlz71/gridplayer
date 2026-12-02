"""A small glass pill over the player that offers to take back a change for a
few seconds: the text, an Undo button and a thin bar running out.

A window of its own, not a child of the player: a video drawn into a window of
its own would cover a child widget.
"""

from __future__ import annotations

from PyQt6.QtCore import QElapsedTimer, QPoint, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PyQt6.QtWidgets import QWidget

from gridplayer.utils.qt import translate

UNDO_VISIBLE_MS = 5000

_PAD = 22
_GAP = 18
_HEIGHT = 52
_BUTTON_PAD = 18
_BAR_HEIGHT = 3
_BOTTOM_MARGIN = 96
_TICK_MS = 33


class UndoToast(QWidget):
    undo_clicked = pyqtSignal()
    expired = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(
            parent,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setMouseTracking(True)

        self._text = ""
        self._label = translate("Undo", "Undo")
        self._button = QRectF()
        self._clock = QElapsedTimer()
        self._remaining = 0.0

        self._tick = QTimer(self)
        self._tick.setInterval(_TICK_MS)
        self._tick.timeout.connect(self._on_tick)

        self._font = QFont(self.font())
        self._font.setPointSizeF(max(self._font.pointSizeF(), 9.0) + 1.5)
        self._bold = QFont(self._font)
        self._bold.setBold(True)

    def offer(self, text: str, duration_ms: int = UNDO_VISIBLE_MS) -> None:
        self._text = text
        self._duration = duration_ms
        self._clock.start()
        self._remaining = 1.0

        text_w = QFontMetrics(self._font).horizontalAdvance(text)
        label_w = QFontMetrics(self._bold).horizontalAdvance(self._label)
        button_w = label_w + 2 * _BUTTON_PAD
        width = _PAD + text_w + _GAP + button_w + _PAD // 2
        self.resize(int(width), _HEIGHT)
        self._button = QRectF(
            width - _PAD // 2 - button_w, 9, button_w, _HEIGHT - 18 - _BAR_HEIGHT
        )

        self._place()
        self.show()
        self.raise_()
        self._tick.start()
        self.update()

    def dismiss(self) -> None:
        self._tick.stop()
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

    def _on_tick(self) -> None:
        # held while the pointer is over it: no pill taken away from under a click
        if self.underMouse() or self.rect().contains(self.mapFromGlobal(QCursor.pos())):
            self._clock.start()
            self._remaining = 1.0
        else:
            self._remaining = max(0.0, 1.0 - self._clock.elapsed() / self._duration)

        if self._remaining <= 0.0:
            self.dismiss()
            self.expired.emit()
            return

        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._button.adjusted(
            -6, -6, 6, 6
        ).contains(event.position()):
            self.dismiss()
            self.undo_clicked.emit()
            event.accept()
            return

        event.ignore()

    def mouseMoveEvent(self, event):
        over = self._button.contains(event.position())
        self.setCursor(
            Qt.CursorShape.PointingHandCursor if over else Qt.CursorShape.ArrowCursor
        )
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        body = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        radius = body.height() / 2

        path = QPainterPath()
        path.addRoundedRect(body, radius, radius)

        fill = QLinearGradient(body.topLeft(), body.bottomLeft())
        fill.setColorAt(0.0, QColor(46, 48, 58, 214))
        fill.setColorAt(1.0, QColor(20, 21, 28, 214))
        painter.fillPath(path, fill)

        sheen = QLinearGradient(body.topLeft(), body.bottomLeft())
        sheen.setColorAt(0.0, QColor(255, 255, 255, 46))
        sheen.setColorAt(0.5, QColor(255, 255, 255, 0))
        painter.fillPath(path, sheen)

        painter.setPen(QPen(QColor(255, 255, 255, 70), 1))
        painter.drawPath(path)

        painter.setPen(QColor(244, 245, 250, 235))
        painter.setFont(self._font)
        painter.drawText(
            QRectF(_PAD, 0, self._button.left() - _PAD - _GAP + 8, _HEIGHT),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._text,
        )

        is_hover = self._button.contains(self.mapFromGlobal(QCursor.pos()).toPointF())
        button_path = QPainterPath()
        button_path.addRoundedRect(
            self._button, self._button.height() / 2, self._button.height() / 2
        )
        painter.fillPath(
            button_path,
            QColor(255, 255, 255, 64 if is_hover else 38),
        )
        painter.setPen(QPen(QColor(255, 255, 255, 90), 1))
        painter.drawPath(button_path)
        painter.setPen(QColor(255, 255, 255, 250))
        painter.setFont(self._bold)
        painter.drawText(self._button, Qt.AlignmentFlag.AlignCenter, self._label)

        # the time left, running out towards the left
        bar_w = (body.width() - 2 * radius) * self._remaining
        if bar_w > 0:
            bar = QRectF(
                body.left() + radius,
                body.bottom() - _BAR_HEIGHT - 3,
                bar_w,
                _BAR_HEIGHT,
            )
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 120))
            painter.drawRoundedRect(bar, _BAR_HEIGHT / 2, _BAR_HEIGHT / 2)
