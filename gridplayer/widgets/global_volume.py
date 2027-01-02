"""A floating glass pill over the player showing the global master volume.

Shown while Ctrl+Alt is held, allowing mouse-wheel or direct bar adjustment
of the overall playback volume without changing any video's own volume level.
"""

from __future__ import annotations

from PyQt6.QtCore import QPoint, QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PyQt6.QtWidgets import QWidget

from gridplayer.params import env

_WIDTH = 310
_HEIGHT = 54
_BOTTOM_MARGIN = 96
_PAD_X = 20
_ICON_SIZE = 22
_TEXT_WIDTH = 48
_GAP = 14
_TRACK_HEIGHT = 8
_KNOB_RADIUS = 7


class GlobalVolumeOverlay(QWidget):
    volume_changed = pyqtSignal(float)
    mute_toggled = pyqtSignal()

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
        self.setFixedSize(_WIDTH, _HEIGHT)

        self._volume = 1.0
        self._is_dragging = False
        self._is_icon_hovered = False
        self._is_bar_hovered = False

        self._font = QFont(self.font())
        self._font.setPointSizeF(max(self._font.pointSizeF(), 9.0) + 1.5)
        self._font.setBold(True)

    @property
    def volume(self) -> float:
        return self._volume

    def set_volume(self, volume: float) -> None:
        clamped = max(0.0, min(1.0, round(volume, 2)))
        if clamped != self._volume:
            self._volume = clamped
            self.update()

    def show_over_parent(self, volume: float) -> None:
        self.set_volume(volume)
        self._place()
        if not self.isVisible():
            if env.IS_MACOS:
                from gridplayer.utils.macos_window import without_window_animation

                without_window_animation(self)
            self.show()
        self.raise_()
        self.update()

    def hide_overlay(self) -> None:
        self._is_dragging = False
        self._is_icon_hovered = False
        self._is_bar_hovered = False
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

    def _icon_rect(self) -> QRectF:
        y = (_HEIGHT - _ICON_SIZE) / 2
        return QRectF(_PAD_X, y, _ICON_SIZE, _ICON_SIZE)

    def _bar_rect(self) -> QRectF:
        left = _PAD_X + _ICON_SIZE + _GAP
        right = _WIDTH - _PAD_X - _TEXT_WIDTH - _GAP
        top = (_HEIGHT - _TRACK_HEIGHT) / 2
        return QRectF(left, top, max(right - left, 20.0), _TRACK_HEIGHT)

    def _bar_hit_rect(self) -> QRectF:
        return self._bar_rect().adjusted(-6, -14, 6, 14)

    def _text_rect(self) -> QRectF:
        return QRectF(_WIDTH - _PAD_X - _TEXT_WIDTH, 0, _TEXT_WIDTH, _HEIGHT)

    def _volume_from_x(self, x: float) -> float:
        bar = self._bar_rect()
        if bar.width() <= 0:
            return 0.0
        ratio = (x - bar.left()) / bar.width()
        return max(0.0, min(1.0, round(ratio, 2)))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            if self._icon_rect().adjusted(-6, -6, 6, 6).contains(pos):
                self.mute_toggled.emit()
                event.accept()
                return
            if self._bar_hit_rect().contains(pos):
                self._is_dragging = True
                self.volume_changed.emit(self._volume_from_x(pos.x()))
                event.accept()
                return
        event.ignore()

    def mouseMoveEvent(self, event):
        pos = event.position()
        if self._is_dragging:
            self.volume_changed.emit(self._volume_from_x(pos.x()))
            event.accept()
            return

        icon_hover = self._icon_rect().adjusted(-6, -6, 6, 6).contains(pos)
        bar_hover = self._bar_hit_rect().contains(pos)
        if icon_hover != self._is_icon_hovered or bar_hover != self._is_bar_hovered:
            self._is_icon_hovered = icon_hover
            self._is_bar_hovered = bar_hover
            self.setCursor(
                Qt.CursorShape.PointingHandCursor
                if (icon_hover or bar_hover)
                else Qt.CursorShape.ArrowCursor
            )
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._is_dragging:
            self._is_dragging = False
            event.accept()
            return
        event.ignore()

    def leaveEvent(self, event):
        if self._is_icon_hovered or self._is_bar_hovered:
            self._is_icon_hovered = False
            self._is_bar_hovered = False
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        body = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        radius = body.height() / 2

        path = QPainterPath()
        path.addRoundedRect(body, radius, radius)

        fill = QLinearGradient(body.topLeft(), body.bottomLeft())
        fill.setColorAt(0.0, QColor(46, 48, 58, 226))
        fill.setColorAt(1.0, QColor(20, 21, 28, 226))
        painter.fillPath(path, fill)

        sheen = QLinearGradient(body.topLeft(), body.bottomLeft())
        sheen.setColorAt(0.0, QColor(255, 255, 255, 46))
        sheen.setColorAt(0.5, QColor(255, 255, 255, 0))
        painter.fillPath(path, sheen)

        painter.setPen(QPen(QColor(255, 255, 255, 72), 1))
        painter.drawPath(path)

        self._paint_speaker_icon(painter, self._icon_rect())
        self._paint_volume_bar(painter, self._bar_rect())

        painter.setPen(QColor(244, 245, 250, 240))
        painter.setFont(self._font)
        painter.drawText(
            self._text_rect(),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
            f"{round(self._volume * 100)}%",
        )

    def _paint_speaker_icon(self, painter: QPainter, rect: QRectF) -> None:
        painter.save()
        color = QColor(255, 255, 255, 255 if self._is_icon_hovered else 225)
        if self._volume <= 0.0:
            color = QColor(255, 130, 130, 240)

        x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()

        speaker = QPainterPath()
        speaker.moveTo(x + w * 0.08, y + h * 0.36)
        speaker.lineTo(x + w * 0.30, y + h * 0.36)
        speaker.lineTo(x + w * 0.54, y + h * 0.16)
        speaker.lineTo(x + w * 0.54, y + h * 0.84)
        speaker.lineTo(x + w * 0.30, y + h * 0.64)
        speaker.lineTo(x + w * 0.08, y + h * 0.64)
        speaker.closeSubpath()

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPath(speaker)

        pen = QPen(color, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        if self._volume <= 0.0:
            painter.drawLine(
                QPointF(x + w * 0.68, y + h * 0.34),
                QPointF(x + w * 0.94, y + h * 0.66),
            )
            painter.drawLine(
                QPointF(x + w * 0.94, y + h * 0.34),
                QPointF(x + w * 0.68, y + h * 0.66),
            )
        else:
            arc1 = QRectF(x + w * 0.52, y + h * 0.30, w * 0.24, h * 0.40)
            painter.drawArc(arc1, -50 * 16, 100 * 16)
            if self._volume >= 0.5:
                arc2 = QRectF(x + w * 0.56, y + h * 0.16, w * 0.38, h * 0.68)
                painter.drawArc(arc2, -50 * 16, 100 * 16)

        painter.restore()

    def _paint_volume_bar(self, painter: QPainter, bar: QRectF) -> None:
        painter.save()
        radius = bar.height() / 2

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 52))
        painter.drawRoundedRect(bar, radius, radius)

        fill_w = bar.width() * self._volume
        if fill_w > 0:
            fill_rect = QRectF(bar.left(), bar.top(), fill_w, bar.height())
            grad = QLinearGradient(fill_rect.topLeft(), fill_rect.topRight())
            grad.setColorAt(0.0, QColor(125, 200, 255, 235))
            grad.setColorAt(1.0, QColor(220, 240, 255, 250))
            painter.setBrush(grad)
            painter.drawRoundedRect(fill_rect, radius, radius)

        knob_x = bar.left() + fill_w
        knob_y = bar.center().y()
        knob_r = _KNOB_RADIUS + (
            1.0 if (self._is_bar_hovered or self._is_dragging) else 0.0
        )
        painter.setBrush(QColor(255, 255, 255, 245))
        painter.setPen(QPen(QColor(20, 21, 28, 120), 1))
        painter.drawEllipse(QPointF(knob_x, knob_y), knob_r, knob_r)

        painter.restore()
