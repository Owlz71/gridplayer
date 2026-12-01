from PyQt6.QtCore import QPointF, QRect, QRectF, Qt
from PyQt6.QtGui import QBrush, QColor, QPainter, QPainterPath, QPen


def draw_volume_on(rect, painter, color_fg, color_bg):
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    _draw_speaker_body(rect, painter, color_fg)

    cx = rect.x() + rect.width() * 0.56
    cy = rect.y() + rect.height() * 0.5
    stroke = max(1.5, rect.height() * 0.075)
    pen = QPen(
        color_fg,
        stroke,
        Qt.PenStyle.SolidLine,
        Qt.PenCapStyle.RoundCap,
    )
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    r1 = rect.height() * 0.16
    r2 = rect.height() * 0.28
    painter.drawArc(QRectF(cx - r1, cy - r1, r1 * 2, r1 * 2), -42 * 16, 84 * 16)
    painter.drawArc(QRectF(cx - r2, cy - r2, r2 * 2, r2 * 2), -46 * 16, 92 * 16)


def draw_volume_off(rect, painter, color_fg, color_bg):
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    _draw_speaker_body(rect, painter, color_fg)

    # Crisp minimal mute cross beside speaker
    cx = rect.x() + rect.width() * 0.72
    cy = rect.y() + rect.height() * 0.5
    arm = rect.height() * 0.13
    pen = QPen(
        color_fg,
        max(1.5, rect.height() * 0.075),
        Qt.PenStyle.SolidLine,
        Qt.PenCapStyle.RoundCap,
    )
    painter.setPen(pen)
    painter.drawLine(QPointF(cx - arm, cy - arm), QPointF(cx + arm, cy + arm))
    painter.drawLine(QPointF(cx + arm, cy - arm), QPointF(cx - arm, cy + arm))


def _draw_speaker_body(rect, painter, color_fg):
    w = rect.width()
    h = rect.height()
    x0 = rect.x() + w * 0.18
    x1 = rect.x() + w * 0.32
    x2 = rect.x() + w * 0.50
    cy = rect.y() + h * 0.5
    half_back = h * 0.13
    half_front = h * 0.28

    path = QPainterPath()
    path.moveTo(x0, cy - half_back)
    path.lineTo(x1, cy - half_back)
    path.lineTo(x2, cy - half_front)
    path.lineTo(x2, cy + half_front)
    path.lineTo(x1, cy + half_back)
    path.lineTo(x0, cy + half_back)
    path.closeSubpath()

    painter.setPen(
        QPen(
            color_fg,
            1.0,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
    )
    painter.setBrush(QBrush(color_fg))
    painter.drawPath(path)


def draw_play(rect, painter, color_fg, color_bg):
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    # Optically centered rounded-vertex play triangle
    left = rect.x() + 6.0
    right = rect.x() + rect.width() - 5.0
    top = rect.y() + 4.5
    bottom = rect.y() + rect.height() - 4.5
    mid_y = rect.y() + rect.height() / 2.0

    path = QPainterPath()
    path.moveTo(left, top)
    path.lineTo(right, mid_y)
    path.lineTo(left, bottom)
    path.closeSubpath()

    painter.setPen(
        QPen(
            color_fg,
            1.6,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
    )
    painter.setBrush(QBrush(color_fg))
    painter.drawPath(path)


def draw_pause(rect, painter, color_fg, color_bg):
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    bar_w = 4.0
    bar_h = rect.height() - 9.0
    top = rect.y() + 4.5
    left1 = rect.x() + 5.5
    left2 = rect.x() + rect.width() - 5.5 - bar_w
    radius = bar_w / 2.0

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(color_fg))
    painter.drawRoundedRect(QRectF(left1, top, bar_w, bar_h), radius, radius)
    painter.drawRoundedRect(QRectF(left2, top, bar_w, bar_h), radius, radius)


def draw_stop(rect, painter, color_fg, color_bg):
    """A soft rounded squircle stop sign, balanced with play and pause."""

    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    side = rect.width() - 10.5
    square = QRectF(
        rect.x() + (rect.width() - side) / 2.0,
        rect.y() + (rect.height() - side) / 2.0,
        side,
        side,
    )

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color_fg)
    painter.drawRoundedRect(square, 2.5, 2.5)


def draw_cross(rect, painter, color_fg, color_bg):
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    inset = max(6.0, rect.width() * 0.28)
    pen = QPen(
        color_fg,
        max(1.8, rect.width() * 0.085),
        Qt.PenStyle.SolidLine,
        Qt.PenCapStyle.RoundCap,
    )
    painter.setPen(pen)

    x1 = rect.x() + inset
    y1 = rect.y() + inset
    x2 = rect.x() + rect.width() - inset
    y2 = rect.y() + rect.height() - inset

    painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))
    painter.drawLine(QPointF(x2, y1), QPointF(x1, y2))


def draw_download(rect, painter, color_fg, color_bg):
    """Modern Liquid Glass downward arrow into a sleek rounded tray."""

    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    side = min(rect.width(), rect.height())
    cx = rect.x() + rect.width() / 2.0
    cy = rect.y() + rect.height() / 2.0
    stroke = max(2.2, side * 0.068)

    pen = QPen(
        color_fg,
        stroke,
        Qt.PenStyle.SolidLine,
        Qt.PenCapStyle.RoundCap,
        Qt.PenJoinStyle.RoundJoin,
    )
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    # Vertical arrow shaft + crisp chevron head
    shaft_top = cy - side * 0.24
    tip_y = cy + side * 0.08
    head_dx = side * 0.145
    head_dy = side * 0.135

    arrow = QPainterPath()
    arrow.moveTo(cx, shaft_top)
    arrow.lineTo(cx, tip_y)
    arrow.moveTo(cx - head_dx, tip_y - head_dy)
    arrow.lineTo(cx, tip_y)
    arrow.lineTo(cx + head_dx, tip_y - head_dy)
    painter.drawPath(arrow)

    # Rounded bottom tray
    tray_w = side * 0.44
    tray_top = cy + side * 0.12
    tray_bottom = cy + side * 0.23
    tray_r = side * 0.055
    left = cx - tray_w / 2.0
    right = cx + tray_w / 2.0

    tray = QPainterPath()
    tray.moveTo(left, tray_top)
    tray.lineTo(left, tray_bottom - tray_r)
    tray.quadTo(left, tray_bottom, left + tray_r, tray_bottom)
    tray.lineTo(right - tray_r, tray_bottom)
    tray.quadTo(right, tray_bottom, right, tray_bottom - tray_r)
    tray.lineTo(right, tray_top)
    painter.drawPath(tray)


def draw_downloaded(rect, painter, color_fg, color_bg):
    """Sleek rounded checkmark indicating the stream is saved locally."""

    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    side = min(rect.width(), rect.height())
    cx = rect.x() + rect.width() / 2.0
    cy = rect.y() + rect.height() / 2.0
    stroke = max(2.4, side * 0.075)

    # Subtle halo ring around checkmark
    ring_color = QColor(color_fg)
    ring_color.setAlpha(95)
    painter.setPen(QPen(ring_color, max(1.6, side * 0.032)))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    ring_r = side * 0.28
    painter.drawEllipse(QPointF(cx, cy), ring_r, ring_r)

    # Bold smooth checkmark
    pen = QPen(
        color_fg,
        stroke,
        Qt.PenStyle.SolidLine,
        Qt.PenCapStyle.RoundCap,
        Qt.PenJoinStyle.RoundJoin,
    )
    painter.setPen(pen)

    check = QPainterPath()
    check.moveTo(cx - side * 0.13, cy + side * 0.01)
    check.lineTo(cx - side * 0.03, cy + side * 0.11)
    check.lineTo(cx + side * 0.15, cy - side * 0.10)
    painter.drawPath(check)


def _draw_arrows(rect, painter, color_fg, is_out):
    """Two arrows along the diagonal: out to the corners, or in from them
    to the middle.

    Each a single path, so that where its lines meet a see-through colour
    is not laid on twice; its head's sides on whole pixels, to be sharp.
    """

    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(_line_pen(color_fg))
    painter.setBrush(Qt.BrushStyle.NoBrush)

    box = _icon_box(rect)
    center = box.center()
    head = round(box.width() * 0.4)
    gap = 1.5

    for corner, sign_x, sign_y in (
        (box.topRight(), 1, -1),
        (box.bottomLeft(), -1, 1),
    ):
        near = QPointF(center.x() + sign_x * gap, center.y() + sign_y * gap)
        tip, tail = (corner, near) if is_out else (near, corner)
        if not is_out:
            tip = QPointF(round(tip.x()), round(tip.y()))

        # the head's two sides, back from its tip along the axes, and the
        # shaft
        back = -1 if is_out else 1
        path = QPainterPath()
        path.moveTo(tip.x() + back * sign_x * head, tip.y())
        path.lineTo(tip)
        path.lineTo(tip.x(), tip.y() + back * sign_y * head)
        path.moveTo(tip)
        path.lineTo(tail)
        painter.drawPath(path)


def draw_grow(rect, painter, color_fg, color_bg):
    _draw_arrows(rect, painter, color_fg, is_out=True)


def draw_shrink(rect, painter, color_fg, color_bg):
    _draw_arrows(rect, painter, color_fg, is_out=False)


def draw_cell_size(rect, painter, color_fg, color_bg):
    """A grid of two by two, its first cell filled: a cell's size picked.
    Its lines on whole pixels, to be sharp."""

    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    box = _icon_box(rect)
    half = round(box.width() / 2)

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color_fg)
    painter.drawRect(QRectF(box.topLeft(), box.center()))

    painter.setPen(QPen(color_fg, 1.8))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRoundedRect(box, 2.0, 2.0)
    painter.drawLine(
        QPointF(box.left() + half, box.top()), QPointF(box.left() + half, box.bottom())
    )
    painter.drawLine(
        QPointF(box.left(), box.top() + half), QPointF(box.right(), box.top() + half)
    )


def _icon_box(rect) -> QRectF:
    return QRectF(QRect(rect).adjusted(6, 6, -6, -6))


def _line_pen(color_fg) -> QPen:
    return QPen(
        color_fg,
        1.8,
        Qt.PenStyle.SolidLine,
        Qt.PenCapStyle.RoundCap,
        Qt.PenJoinStyle.RoundJoin,
    )


def _part(box: QRectF, left, top, right, bottom) -> QRectF:
    # a part of the box, its edges as shares of the box's width and height
    return QRectF(
        box.left() + left * box.width(),
        box.top() + top * box.height(),
        (right - left) * box.width(),
        (bottom - top) * box.height(),
    )


def _draw_corners(painter, color_fg, box: QRectF, arm: float):
    """The four corners of a box, each a line along either edge."""

    path = QPainterPath()
    for corner, sign_x, sign_y in (
        (box.topLeft(), 1, 1),
        (box.topRight(), -1, 1),
        (box.bottomRight(), -1, -1),
        (box.bottomLeft(), 1, -1),
    ):
        path.moveTo(corner.x() + sign_x * arm, corner.y())
        path.lineTo(corner)
        path.lineTo(corner.x(), corner.y() + sign_y * arm)

    painter.setPen(_line_pen(color_fg))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(path)


def _fill(painter, color_fg, box: QRectF):
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color_fg)
    painter.drawRoundedRect(box, 1.0, 1.0)


def draw_fill_space(rect, painter, color_fg, color_bg):
    """A tile in the middle and the corners of the room round it: the tile
    made as big as the room. As the icon grid-fill-space."""

    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    box = _icon_box(rect)
    _draw_corners(painter, color_fg, box, box.width() * 0.26)
    _fill(painter, color_fg, _part(box, 0.34, 0.34, 0.66, 0.66))


def draw_fit_video(rect, painter, color_fg, color_bg):
    """A picture and the corners of the tile close round it: the tile made
    the picture's shape. As the icon grid-fit-tile."""

    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    # opened up from the icon's, the button's being so small
    box = _icon_box(rect)
    _draw_corners(painter, color_fg, _part(box, 0, 0.16, 1, 0.84), box.width() * 0.28)
    _fill(painter, color_fg, _part(box, 0.26, 0.38, 0.74, 0.62))


def draw_lock(rect, painter, color_fg, color_bg):
    """A padlock: the tile locked."""

    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    box = _icon_box(rect)
    body = QRectF(box.left(), box.top() + box.height() * 0.45, box.width(), 0)
    body.setBottom(box.bottom())

    shackle = box.width() * 0.6
    arc = QRectF(box.center().x() - shackle / 2, box.top(), shackle, box.height() * 0.6)
    path = QPainterPath()
    path.moveTo(arc.left(), body.top())
    path.lineTo(arc.left(), arc.center().y())
    path.arcTo(arc, 180, -180)
    path.lineTo(arc.right(), body.top())

    painter.setPen(_line_pen(color_fg))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(path)

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color_fg)
    painter.drawRoundedRect(body, 2.0, 2.0)


def draw_list(rect, painter, color_fg, color_bg):
    """Three sleek rounded lines, the list's sign."""

    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    thickness = max(1.8, rect.height() / 5.0)
    radius = thickness / 2.0

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(color_fg))
    for row in range(3):
        y = rect.y() + (rect.height() - thickness) * row / 2.0
        painter.drawRoundedRect(
            QRectF(rect.x(), y, rect.width(), thickness), radius, radius
        )


def draw_spin_circle(
    rect: QRect, painter: QPainter, color_fg: QColor, color_bg: QColor, spin: int
):
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    side = min(rect.width(), rect.height())
    inset = max(5.0, side * 0.22)
    stroke = max(2.2, side * 0.085)
    rect_spin = QRectF(rect).adjusted(inset, inset, -inset, -inset)

    # Subtle track under spinning arc for larger controls
    if side >= 40:
        track = QColor(color_fg)
        track.setAlpha(55)
        painter.setPen(QPen(track, stroke))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(rect_spin)

    # a ring with a gap going round, drawn rather than cut out of the ring:
    # the box under it may let the picture through
    painter.setPen(
        QPen(color_fg, stroke, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    )
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawArc(rect_spin, (-spin + 90) * 16, 16 * 260)
