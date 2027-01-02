"""The settings pages' own controls: a switch for what is on or off, a
row of buttons for a choice short enough to show all of it, and buttons
that stay pressed for some of a few."""

from PyQt6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PyQt6.QtWidgets import (
    QAbstractButton,
    QAbstractSpinBox,
    QCheckBox,
    QFrame,
    QLabel,
    QLayout,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

# the round corners of a card of settings, and of a list or a table's box
CARD_RADIUS = 6

# a button that is only an icon, as small as the icon lets it be
ICON_BUTTON_SIZE = QSize(24, 24)
# between a list's box and the list in it, for its square corners to be
# clear of the round ones
BOX_PADDING = 3

# how much lighter than a card a field on it is, in the dark theme
FIELD_LIGHTER = 128

SWITCH_SIZE = QSize(36, 20)
SWITCH_KNOB_MARGIN = 3
# room around the track for the ring that shows the keyboard is on it
FOCUS_MARGIN = 2

# how the switch and the buttons look while greyed out
DISABLED_OPACITY = 0.4

SEGMENT_PADDING = 10
SEGMENTS_HEIGHT = 24
SEGMENTS_RADIUS = 4
# a segment's icon, in place of its text
SEGMENT_ICON = 16

# between the buttons of ToggleChips, and between their lines
CHIPS_SPACING = 6


# the theme's colours, by the names gridplayer.params.theme gives them,
# as it put them in the palette
_ROLES = {
    "text": QPalette.ColorRole.Text,
    "base": QPalette.ColorRole.Base,
    "window": QPalette.ColorRole.Window,
    "button": QPalette.ColorRole.Button,
    "highlight": QPalette.ColorRole.Highlight,
}


def theme_color(widget: QWidget, name: str) -> QColor:
    """Read off the palette at each paint, as the theme put it there, rather
    than worked out from the settings and the system again: the two can
    differ until the theme is applied.

    Always the active colours: a greyed-out control fades as a whole.
    """

    return widget.palette().color(QPalette.ColorGroup.Active, _ROLES[name])


def _is_dark(widget: QWidget) -> bool:
    return theme_color(widget, "base").lightness() < 128


def icon_button(icon: str, tooltip: str = "") -> QPushButton:
    """An icon alone, with what it does in its tooltip and its accessible
    name, which stays when the tooltip says why it's greyed out. Not the
    dialog's default once clicked: Enter is still OK."""

    button = QPushButton(QIcon.fromTheme(icon), "")
    button.setToolTip(tooltip)
    button.setAccessibleName(tooltip)
    button.setFixedSize(ICON_BUTTON_SIZE)
    button.setAutoDefault(False)
    return button


def paint_card(widget: QWidget) -> QPainter:
    """The widget as a card: round corners, on the base colour. The painter,
    for what else goes on it."""

    painter = QPainter(widget)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(theme_color(widget, "highlight"))
    painter.setBrush(theme_color(widget, "base"))
    painter.drawRoundedRect(
        QRectF(widget.rect()).adjusted(0.5, 0.5, -0.5, -0.5),
        CARD_RADIUS,
        CARD_RADIUS,
    )
    return painter


def fit_fields(card: QWidget):
    """The fields on a card a shade lighter than it in the dark theme,
    where they are filled with the card's own colour and their edge is
    barely darker than it. Again on each change of theme."""

    fill = theme_color(card, "base")
    if _is_dark(card):
        fill = fill.lighter(FIELD_LIGHTER)

    for field in card.findChildren((QLineEdit, QAbstractSpinBox)):
        palette = field.palette()
        palette.setColor(QPalette.ColorRole.Base, fill)
        field.setPalette(palette)


def format_duration_seconds(seconds: int) -> str:
    """Format seconds concisely for range slider labels (e.g. 20s, 1m 30s, 2m)."""
    sec = max(0, int(seconds))
    if sec < 60:
        return f"{sec}s"
    mins, rem = divmod(sec, 60)
    if rem == 0:
        return f"{mins}m"
    return f"{mins}m {rem}s"


def parse_range_str(
    raw: str | object,
    minimum: int,
    maximum: int,
    default: tuple[int, int],
) -> tuple[int, int]:
    """Parse a 'low-high' range string, clamping to [minimum, maximum]."""
    low, high = default
    if isinstance(raw, str):
        parts = raw.strip().split("-", 1)
        if len(parts) == 2:
            try:
                low = round(float(parts[0].strip()))
                high = round(float(parts[1].strip()))
            except ValueError:
                low, high = default
    low = max(minimum, min(maximum, low))
    high = max(minimum, min(maximum, high))
    if low > high:
        low, high = high, low
    return low, high


class RangeSlider(QWidget):
    """Dual-handle range progress bar for min..max duration settings."""

    range_changed = pyqtSignal(str)

    _HANDLE_R = 7.0
    _TRACK_H = 5.0
    _LABEL_WIDTH = 104
    _GAP = 10

    def __init__(
        self,
        minimum: int,
        maximum: int,
        step: int = 1,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._min = int(minimum)
        self._max = max(self._min + 1, int(maximum))
        self._step = max(1, int(step))
        self._low = self._min
        self._high = self._max
        self._active_handle: str | None = None  # "low" | "high" | None
        self._hovered_handle: str | None = None

        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.setMinimumWidth(240)
        self.setFixedHeight(28)

    def value_str(self) -> str:
        return f"{self._low}-{self._high}"

    def set_value_str(self, raw: str) -> None:
        low, high = parse_range_str(
            raw, self._min, self._max, (self._low, self._high)
        )
        if (low, high) != (self._low, self._high):
            self._low, self._high = low, high
            self.update()

    def formatted_text(self) -> str:
        return (
            f"{format_duration_seconds(self._low)}"
            f" - {format_duration_seconds(self._high)}"
        )

    def _track_bounds(self) -> tuple[float, float, float]:
        left = self._HANDLE_R + 2.0
        right = max(left + 20.0, self.width() - self._LABEL_WIDTH - self._GAP - self._HANDLE_R)
        cy = self.height() / 2.0
        return left, right, cy

    def _val_to_x(self, val: int) -> float:
        left, right, _ = self._track_bounds()
        span = max(1, self._max - self._min)
        ratio = (val - self._min) / float(span)
        return left + ratio * (right - left)

    def _x_to_val(self, x: float) -> int:
        left, right, _ = self._track_bounds()
        ratio = max(0.0, min(1.0, (x - left) / max(1.0, right - left)))
        raw = self._min + ratio * (self._max - self._min)
        snapped = self._min + round((raw - self._min) / self._step) * self._step
        return int(max(self._min, min(self._max, snapped)))

    def _pick_handle(self, pos: QPointF) -> str | None:
        lx = self._val_to_x(self._low)
        hx = self._val_to_x(self._high)
        dl = abs(pos.x() - lx)
        dh = abs(pos.x() - hx)
        if dl <= dh:
            if dl <= self._HANDLE_R + 6.0:
                return "low"
        elif dh <= self._HANDLE_R + 6.0:
            return "high"
        return None

    def _set_handle_value(self, handle: str, val: int) -> None:
        old = (self._low, self._high)
        if handle == "low":
            self._low = max(self._min, min(val, self._high))
        else:
            self._high = min(self._max, max(val, self._low))
        if (self._low, self._high) != old:
            self.update()
            self.range_changed.emit(self.value_str())

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            _left, right, _ = self._track_bounds()
            if pos.x() <= right + self._HANDLE_R + 4.0:
                lx = self._val_to_x(self._low)
                hx = self._val_to_x(self._high)
                if abs(pos.x() - lx) < abs(pos.x() - hx):
                    self._active_handle = "low"
                elif abs(pos.x() - hx) < abs(pos.x() - lx):
                    self._active_handle = "high"
                else:
                    self._active_handle = "low" if pos.x() < lx else "high"
                self._set_handle_value(self._active_handle, self._x_to_val(pos.x()))
                self.update()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        pos = event.position()
        if self._active_handle is not None:
            self._set_handle_value(self._active_handle, self._x_to_val(pos.x()))
            event.accept()
            return
        hit = self._pick_handle(pos)
        if hit != self._hovered_handle:
            self._hovered_handle = hit
            self.setCursor(
                Qt.CursorShape.PointingHandCursor
                if hit is not None
                else Qt.CursorShape.ArrowCursor
            )
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._active_handle:
            self._active_handle = None
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event):
        if self._hovered_handle is not None:
            self._hovered_handle = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()
        super().leaveEvent(event)

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if delta == 0:
            super().wheelEvent(event)
            return
        pos = event.position()
        lx = self._val_to_x(self._low)
        hx = self._val_to_x(self._high)
        handle = "low" if abs(pos.x() - lx) <= abs(pos.x() - hx) else "high"
        step = self._step if delta > 0 else -self._step
        current = self._low if handle == "low" else self._high
        self._set_handle_value(handle, current + step)
        event.accept()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        if not self.isEnabled():
            painter.setOpacity(DISABLED_OPACITY)

        left, right, cy = self._track_bounds()
        lx = self._val_to_x(self._low)
        hx = self._val_to_x(self._high)

        # Base track
        track_color = theme_color(self, "text")
        track_color.setAlpha(48 if _is_dark(self) else 36)
        track_rect = QRectF(
            left, cy - self._TRACK_H / 2.0, right - left, self._TRACK_H
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track_color)
        painter.drawRoundedRect(
            track_rect, self._TRACK_H / 2.0, self._TRACK_H / 2.0
        )

        # Active selected interval bar
        accent = theme_color(self, "highlight")
        if accent.lightness() < 80 and _is_dark(self):
            accent = QColor(96, 165, 250)
        sel_rect = QRectF(
            lx, cy - self._TRACK_H / 2.0, max(2.0, hx - lx), self._TRACK_H
        )
        painter.setBrush(accent)
        painter.drawRoundedRect(sel_rect, self._TRACK_H / 2.0, self._TRACK_H / 2.0)

        # Left and right circular handles
        for name, x in (("low", lx), ("high", hx)):
            is_hot = self._active_handle == name or self._hovered_handle == name
            r = self._HANDLE_R + (1.0 if is_hot else 0.0)
            painter.setPen(QPen(accent, 2.0))
            painter.setBrush(theme_color(self, "base"))
            painter.drawEllipse(QPointF(x, cy), r, r)

        # Formatted duration interval readout on the right
        text_rect = QRectF(
            right + self._HANDLE_R + self._GAP,
            0.0,
            max(40.0, self.width() - (right + self._HANDLE_R + self._GAP)),
            float(self.height()),
        )
        painter.setPen(theme_color(self, "text"))
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
            self.formatted_text(),
        )


class RoundedBox(QWidget):
    """A list or a table in a box with round corners, as a card of settings
    has, in place of its own square frame."""

    def __init__(self, view: QFrame):
        super().__init__()

        view.setFrameShape(QFrame.Shape.NoFrame)
        self.setSizePolicy(view.sizePolicy())
        # by name in the theme's style sheet, which gives a table's header
        # no edges of its own, only a line under it
        self.setObjectName("rounded_box")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(BOX_PADDING, BOX_PADDING, BOX_PADDING, BOX_PADDING)
        lay.addWidget(view)

    def paintEvent(self, event):
        paint_card(self)


class Switch(QCheckBox):
    """A checkbox drawn as a switch: dark when on, light grey when off.

    Its label is a ToggleLabel of its own, to the left of the row.
    """

    def __init__(self, parent=None):
        super().__init__(parent)

        # by the keyboard, not by a click, so the ring shows only for keys
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def sizeHint(self):
        return SWITCH_SIZE + QSize(2 * FOCUS_MARGIN, 2 * FOCUS_MARGIN)

    def minimumSizeHint(self):
        return self.sizeHint()

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        if not self.isEnabled():
            painter.setOpacity(DISABLED_OPACITY)

        track = QRectF(
            (self.width() - SWITCH_SIZE.width()) / 2,
            (self.height() - SWITCH_SIZE.height()) / 2,
            SWITCH_SIZE.width(),
            SWITCH_SIZE.height(),
        )
        radius = track.height() / 2

        if self.hasFocus():
            painter.setPen(theme_color(self, "text"))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            ring = track.adjusted(-1.5, -1.5, 1.5, 1.5)
            painter.drawRoundedRect(ring, radius + 1.5, radius + 1.5)

        is_on = self.isChecked()

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme_color(self, "text" if is_on else "highlight"))
        painter.drawRoundedRect(track, radius, radius)

        knob = track.height() - 2 * SWITCH_KNOB_MARGIN
        if is_on:
            left = track.right() - SWITCH_KNOB_MARGIN - knob
            fill = "base"
        else:
            left = track.left() + SWITCH_KNOB_MARGIN
            # light on the grey either way: dark on dark would be lost
            fill = "text" if _is_dark(self) else "base"
        painter.setBrush(theme_color(self, fill))
        painter.drawEllipse(QRectF(left, track.top() + SWITCH_KNOB_MARGIN, knob, knob))


class ToggleLabel(QLabel):
    """A switch's label: clicking it flips the switch, as a checkbox's own
    text would."""

    def __init__(self, text: str, switch: Switch):
        super().__init__(text)
        self._switch = switch

    def mouseReleaseEvent(self, event):
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self.rect().contains(event.pos())
            and self._switch.isEnabled()
        ):
            self._switch.click()
        super().mouseReleaseEvent(event)


class FlowLayout(QLayout):
    """Left to right, onto the next line where the line is full."""

    def __init__(self, parent=None, spacing: int = 0):
        super().__init__(parent)
        self._items = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._lay_out(QRect(0, 0, width, 0), move=False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._lay_out(rect, move=True)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        return size

    def _lay_out(self, rect, move):
        x, y, line_height = rect.x(), rect.y(), 0

        for item in self._items:
            hint = item.sizeHint()
            if x + hint.width() > rect.right() + 1 and line_height > 0:
                x = rect.x()
                y += line_height + self._spacing
                line_height = 0
            if move:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self._spacing
            line_height = max(line_height, hint.height())

        return y + line_height - rect.y()


class ToggleBox(QAbstractButton):
    """A name in a box, filled while it is on, as the part of a
    SegmentedChoice picked is."""

    padding = SEGMENT_PADDING
    box_height = SEGMENTS_HEIGHT
    # None for round ends, a pill
    radius: float | None = SEGMENTS_RADIUS
    # the box while off
    off_color = "button"

    def __init__(self, text: str):
        super().__init__()
        self.setText(text)
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def sizeHint(self):
        width = self.fontMetrics().horizontalAdvance(self.text())
        return QSize(width + 2 * self.padding, self.box_height)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        is_enabled = self.isEnabled()
        if not is_enabled:
            painter.setOpacity(DISABLED_OPACITY)

        is_on = self.isChecked()
        if is_on:
            painter.setPen(theme_color(self, "text"))
            painter.setBrush(theme_color(self, "text"))
        else:
            is_hovered = self.underMouse() and is_enabled
            painter.setPen(theme_color(self, "highlight"))
            painter.setBrush(
                theme_color(self, "highlight" if is_hovered else self.off_color)
            )
        if self.hasFocus():
            painter.setPen(theme_color(self, "text"))

        box = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = box.height() / 2 if self.radius is None else self.radius
        painter.drawRoundedRect(box, radius, radius)

        painter.setPen(theme_color(self, "base" if is_on else "text"))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.text())

    def enterEvent(self, event):
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.update()
        super().leaveEvent(event)


class ToggleChips(QWidget):
    """Some of a few short items, each a button that stays pressed while it
    is on, onto the next line where the line is full."""

    changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)

        self._chips: dict = {}
        self._flow = FlowLayout(self, CHIPS_SPACING)

    def set_choices(self, choices: dict) -> None:
        """value -> text"""

        for value, text in choices.items():
            chip = ToggleBox(text)
            chip.toggled.connect(lambda *_: self.changed.emit())
            self._chips[value] = chip
            self._flow.addWidget(chip)

    def set_picked(self, picked: frozenset) -> None:
        for value, chip in self._chips.items():
            chip.blockSignals(True)
            chip.setChecked(value in picked)
            chip.blockSignals(False)

    def picked(self) -> frozenset:
        return frozenset(v for v, chip in self._chips.items() if chip.isChecked())


class SegmentedChoice(QWidget):
    """A choice of a few short items, side by side as one row of buttons:
    each its text, or its icon, the text then the tip over it.

    Answers what a settings form asks of a QComboBox, so the two can stand
    in for each other.
    """

    currentIndexChanged = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)

        self._items: list[tuple[str, object]] = []
        self._icons: list[QIcon | None] = []
        self._current = -1
        self._hovered = -1

        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    # what a combo answers

    def addItem(self, text: str, data=None, icon: QIcon | None = None):
        self._items.append((text, data))
        self._icons.append(icon)
        if self._current < 0:
            self._current = 0
            self.currentIndexChanged.emit(0)
        self.updateGeometry()
        self.update()

    def clear(self):
        self._items = []
        self._icons = []
        self._current = -1
        self.updateGeometry()
        self.update()

    def count(self) -> int:
        return len(self._items)

    def itemText(self, index: int) -> str:
        return self._items[index][0]

    def itemData(self, index: int):
        return self._items[index][1]

    def findData(self, data) -> int:
        for index, (_, item_data) in enumerate(self._items):
            if item_data == data:
                return index
        return -1

    def currentIndex(self) -> int:
        return self._current

    def currentData(self):
        return self._items[self._current][1] if self._current >= 0 else None

    def currentText(self) -> str:
        return self._items[self._current][0] if self._current >= 0 else ""

    def setCurrentIndex(self, index: int):
        if not -1 <= index < len(self._items) or index == self._current:
            return
        self._current = index
        self.update()
        self.currentIndexChanged.emit(index)

    # drawn

    def _widths(self) -> list[int]:
        metrics = self.fontMetrics()
        return [
            (SEGMENT_ICON if icon is not None else metrics.horizontalAdvance(text))
            + 2 * SEGMENT_PADDING
            for (text, _), icon in zip(self._items, self._icons, strict=True)
        ]

    def _segments(self) -> list[QRectF]:
        segments, left = [], 0.5
        for width in self._widths():
            segments.append(QRectF(left, 0.5, width, self.height() - 1))
            left += width
        return segments

    def sizeHint(self):
        return QSize(sum(self._widths()) + 1, SEGMENTS_HEIGHT)

    def minimumSizeHint(self):
        return self.sizeHint()

    def _segment_at(self, pos) -> int:
        for index, segment in enumerate(self._segments()):
            if segment.left() <= pos.x() < segment.right():
                return index
        return -1

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        is_enabled = self.isEnabled()
        if not is_enabled:
            painter.setOpacity(DISABLED_OPACITY)

        segments = self._segments()
        if not segments:
            return

        outline = QRectF(segments[0].topLeft(), segments[-1].bottomRight())
        shape = QPainterPath()
        shape.addRoundedRect(outline, SEGMENTS_RADIUS, SEGMENTS_RADIUS)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme_color(self, "button"))
        painter.drawPath(shape)

        painter.save()
        painter.setClipPath(shape)
        for index, segment in enumerate(segments):
            if index == self._current:
                painter.fillRect(segment, theme_color(self, "text"))
            elif index == self._hovered and is_enabled:
                painter.fillRect(segment, theme_color(self, "highlight"))
        painter.restore()

        painter.setPen(theme_color(self, "highlight"))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(shape)
        for segment in segments[1:]:
            painter.drawLine(segment.topLeft(), segment.bottomLeft())

        if self.hasFocus():
            painter.setPen(theme_color(self, "text"))
            painter.drawRoundedRect(
                outline.adjusted(1, 1, -1, -1), SEGMENTS_RADIUS, SEGMENTS_RADIUS
            )

        for index, (segment, (text, _), icon) in enumerate(
            zip(segments, self._items, self._icons, strict=True)
        ):
            is_current = index == self._current
            color = theme_color(self, "base" if is_current else "text")
            if icon is not None:
                place = QRectF(0, 0, SEGMENT_ICON, SEGMENT_ICON)
                place.moveCenter(segment.center())
                painter.drawPixmap(place.topLeft(), self._tinted(icon, color))
                continue
            painter.setPen(color)
            painter.drawText(segment, Qt.AlignmentFlag.AlignCenter, text)

    def _tinted(self, icon: QIcon, color: QColor) -> QPixmap:
        # an icon all in the color, as the text would be
        ratio = self.devicePixelRatioF()
        side = round(SEGMENT_ICON * ratio)
        tinted = QPixmap(side, side)
        tinted.fill(Qt.GlobalColor.transparent)
        painter = QPainter(tinted)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawPixmap(tinted.rect(), icon.pixmap(QSize(side, side)))
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        painter.fillRect(tinted.rect(), color)
        painter.end()
        tinted.setDevicePixelRatio(ratio)
        return tinted

    # picked

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            index = self._segment_at(event.pos())
            if index >= 0:
                self.setCurrentIndex(index)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        hovered = self._segment_at(event.pos())
        if hovered != self._hovered:
            self._hovered = hovered
            if hovered >= 0 and self._icons[hovered] is not None:
                # an icon's text, the tip over it
                self.setToolTip(self._items[hovered][0])
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self._hovered = -1
        self.update()
        super().leaveEvent(event)

    def keyPressEvent(self, event):
        steps = {Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1}
        if event.key() in steps and self._items:
            index = self._current + steps[event.key()]
            self.setCurrentIndex(max(0, min(index, len(self._items) - 1)))
            return
        super().keyPressEvent(event)
