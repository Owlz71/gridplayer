"""Default empty-window local video library grid.

Displayed when all playlists/videos are closed: lists every locally remembered
video (referenced by any saved/recent playlist, cached in local stream cache,
or in recent videos) as medium-large thumbnail cards with two-step trash
deletion:
  1. Hover card -> top-right floating trash button appears.
  2. Click top-right trash -> card dims & turns grayscale, large trash button
     appears in the center of the thumbnail.
  3. Click center large trash -> moves file / cache entry to the Recycle Bin.
"""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor

from PyQt6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PyQt6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from gridplayer.settings import Settings
from gridplayer.utils.drop_zone import DropIndicator
from gridplayer.utils.qt import translate
from gridplayer.utils.video_library import (
    THUMB_HEIGHT,
    THUMB_WIDTH,
    LibraryPlaylist,
    LibraryVideo,
    delete_library_playlist,
    delete_library_video,
    discover_library_playlists,
    discover_library_videos,
    extract_local_video_thumbnail,
    format_file_size,
)
from gridplayer.widgets.canvas import take_canvas_color
from gridplayer.widgets.empty_cell import EmptyCell
from gridplayer.widgets.video_overlay_elements import OverlayDropIndicator

CARD_THUMB_W = 240
CARD_THUMB_H = 135
CARD_PAD = 8
CARD_FOOTER_H = 44
CARD_W = CARD_THUMB_W + CARD_PAD * 2
CARD_H = CARD_THUMB_H + CARD_PAD * 2 + CARD_FOOTER_H
MIN_CARD_W = 100
MAX_CARD_W = 440
ZOOM_STEP_PX = 24
GRID_SPACING = 12
GRID_MARGIN = 16

_SMALL_TRASH_SIZE = 30
_LARGE_TRASH_SIZE = 60
_THUMB_WORKERS = 4


def _paint_trash_icon(
    painter: QPainter, cx: float, cy: float, scale: float, color: QColor
) -> None:
    """Draw a crisp vector trash can centered at (cx, cy)."""
    painter.save()
    painter.translate(cx, cy)
    painter.scale(scale, scale)

    pen = QPen(color, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    # Lid handle & lid line
    painter.drawLine(QPointF(-2.2, -6.2), QPointF(2.2, -6.2))
    painter.drawLine(QPointF(-6.0, -4.2), QPointF(6.0, -4.2))

    # Bin body (tapered trapezoid)
    body = QPainterPath()
    body.moveTo(-4.6, -4.2)
    body.lineTo(-3.8, 5.6)
    body.quadTo(-3.7, 6.4, -2.9, 6.4)
    body.lineTo(2.9, 6.4)
    body.quadTo(3.7, 6.4, 3.8, 5.6)
    body.lineTo(4.6, -4.2)
    painter.drawPath(body)

    # Inner vertical ribs
    painter.drawLine(QPointF(-1.6, -1.6), QPointF(-1.3, 3.8))
    painter.drawLine(QPointF(1.6, -1.6), QPointF(1.3, 3.8))

    painter.restore()


class LibraryVideoCard(QWidget):
    """Medium-large thumbnail card with two-step hover -> confirm trash deletion."""

    is_interactive_card = True

    open_requested = pyqtSignal(object)
    armed_changed = pyqtSignal(object, bool)
    delete_confirmed = pyqtSignal(object)

    def __init__(self, entry: LibraryVideo, card_width: int = CARD_W, parent=None):
        super().__init__(parent)
        self.entry = entry

        self._card_w = CARD_W
        self._thumb_w = CARD_THUMB_W
        self._thumb_h = CARD_THUMB_H
        self._card_h = CARD_H
        self._pad = CARD_PAD
        self._footer_h = CARD_FOOTER_H

        self.set_card_width(card_width)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._thumb: QImage | None = None
        self._gray_thumb: QImage | None = None
        self._hovered = False
        self._small_trash_hovered = False
        self._large_trash_hovered = False
        self._armed = False
        self._deleting = False

        self._title_font = QFont(self.font())
        self._title_font.setPointSizeF(max(self._title_font.pointSizeF(), 9.0))
        self._title_font.setBold(True)

        self._meta_font = QFont(self.font())
        self._meta_font.setPointSizeF(max(self._meta_font.pointSizeF() - 1.0, 8.0))

        self.setToolTip(str(entry.path))

    @property
    def is_armed(self) -> bool:
        return self._armed

    def set_card_width(self, card_width: int) -> None:
        cw = max(MIN_CARD_W, min(MAX_CARD_W, int(card_width)))
        pad = 6 if cw < 180 else CARD_PAD
        footer_h = 36 if cw < 180 else CARD_FOOTER_H
        tw = max(40, cw - pad * 2)
        th = max(32, round(tw * 9 / 16))
        self._card_w = cw
        self._pad = pad
        self._footer_h = footer_h
        self._thumb_w = tw
        self._thumb_h = th
        self._card_h = th + pad * 2 + footer_h
        self.setFixedSize(self._card_w, self._card_h)
        self.update()

    def set_armed(self, armed: bool) -> None:
        armed = bool(armed)
        if self._armed == armed:
            return
        self._armed = armed
        self._small_trash_hovered = False
        self._large_trash_hovered = False
        self.update()
        self.armed_changed.emit(self, armed)

    def set_deleting(self, deleting: bool) -> None:
        self._deleting = bool(deleting)
        self.update()

    def set_thumbnail(self, image: QImage | None) -> None:
        if image is None or image.isNull():
            return
        self._thumb = image
        self._gray_thumb = image.convertToFormat(QImage.Format.Format_Grayscale8)
        self.update()

    def _thumb_rect(self) -> QRectF:
        return QRectF(self._pad, self._pad, self._thumb_w, self._thumb_h)

    def _small_trash_rect(self) -> QRectF:
        tr = self._thumb_rect()
        size = min(_SMALL_TRASH_SIZE, max(22, int(self._thumb_h * 0.3)))
        inset = 5 if size < _SMALL_TRASH_SIZE else 8
        return QRectF(
            tr.right() - size - inset,
            tr.top() + inset,
            size,
            size,
        )

    def _large_trash_rect(self) -> QRectF:
        tr = self._thumb_rect()
        size = min(_LARGE_TRASH_SIZE, max(36, int(self._thumb_h * 0.58)))
        return QRectF(
            tr.center().x() - size / 2.0,
            tr.center().y() - size / 2.0,
            size,
            size,
        )

    def enterEvent(self, event):
        self._hovered = True
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._small_trash_hovered = False
        self._large_trash_hovered = False
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.update()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event):
        pos = event.position()
        small_hit = (
            self._hovered and not self._armed and self._small_trash_rect().contains(pos)
        )
        large_hit = self._armed and self._large_trash_rect().contains(pos)
        if (
            small_hit != self._small_trash_hovered
            or large_hit != self._large_trash_hovered
        ):
            self._small_trash_hovered = small_hit
            self._large_trash_hovered = large_hit
            self.update()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self._deleting:
            super().mousePressEvent(event)
            return

        pos = event.position()

        if self._armed:
            if self._large_trash_rect().contains(pos):
                self.set_deleting(True)
                self.delete_confirmed.emit(self)
            else:
                # Clicking anywhere outside the large trash button cancels deletion
                self.set_armed(False)
            event.accept()
            return

        if self._small_trash_rect().contains(pos):
            self.set_armed(True)
            event.accept()
            return

        self.open_requested.emit(self.entry)
        event.accept()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        card_rect = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        card_path = QPainterPath()
        card_path.addRoundedRect(card_rect, 10.0, 10.0)

        # Card surface
        if self._armed:
            bg = QColor(24, 25, 30, 235)
            rim = QColor(220, 68, 82, 145)
        elif self._hovered:
            bg = QColor(36, 39, 48, 235)
            rim = QColor(255, 255, 255, 86)
        else:
            bg = QColor(26, 28, 36, 220)
            rim = QColor(255, 255, 255, 34)

        painter.fillPath(card_path, bg)
        painter.setPen(QPen(rim, 1.0))
        painter.drawPath(card_path)

        # Thumbnail region
        thumb_rect = self._thumb_rect()
        thumb_path = QPainterPath()
        thumb_path.addRoundedRect(thumb_rect, 7.0, 7.0)

        painter.save()
        painter.setClipPath(thumb_path)
        painter.fillRect(thumb_rect, QColor(14, 15, 20))

        img = self._gray_thumb if self._armed else self._thumb
        if img is not None and not img.isNull():
            self._paint_thumbnail_image(painter, img, thumb_rect)
        else:
            self._paint_placeholder(painter, thumb_rect)

        if self._armed:
            # Dim & darken the entire thumbnail when armed for deletion
            painter.fillRect(thumb_rect, QColor(10, 11, 16, 168))
        painter.restore()

        # Title + meta footer
        footer_top = thumb_rect.bottom() + (4 if self._footer_h < CARD_FOOTER_H else 6)
        title_h = 16 if self._footer_h < CARD_FOOTER_H else 20
        meta_h = 14 if self._footer_h < CARD_FOOTER_H else 16
        title_rect = QRectF(self._pad + 2, footer_top, self._thumb_w - 4, title_h)
        meta_rect = QRectF(
            self._pad + 2, footer_top + title_h, self._thumb_w - 4, meta_h
        )

        title_alpha = 115 if self._armed else 242
        meta_alpha = 85 if self._armed else 155

        painter.setFont(self._title_font)
        painter.setPen(QColor(244, 246, 252, title_alpha))
        elided_title = QFontMetrics(self._title_font).elidedText(
            self.entry.title, Qt.TextElideMode.ElideRight, int(title_rect.width())
        )
        painter.drawText(
            title_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            elided_title,
        )

        meta_parts: list[str] = []
        size_txt = format_file_size(self.entry.file_size)
        if size_txt:
            meta_parts.append(size_txt)
        if self.entry.playlists:
            meta_parts.append(", ".join(self.entry.playlists[:2]))
        elif self.entry.cache_entry_dir is not None:
            meta_parts.append(translate("Library", "Cached"))
        meta_txt = " · ".join(meta_parts)

        painter.setFont(self._meta_font)
        painter.setPen(QColor(200, 206, 222, meta_alpha))
        elided_meta = QFontMetrics(self._meta_font).elidedText(
            meta_txt, Qt.TextElideMode.ElideRight, int(meta_rect.width())
        )
        painter.drawText(
            meta_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            elided_meta,
        )

        # Overlay buttons: hover small top-right trash OR armed large center trash
        if self._armed:
            large_rect = self._large_trash_rect()
            btn_color = QColor(235, 58, 72, 248 if self._large_trash_hovered else 224)
            painter.setPen(QPen(QColor(255, 255, 255, 130), 1.5))
            painter.setBrush(btn_color)
            painter.drawEllipse(large_rect)
            _paint_trash_icon(
                painter,
                large_rect.center().x(),
                large_rect.center().y(),
                scale=large_rect.width() / 29.0,
                color=QColor(255, 255, 255, 252),
            )
        elif self._hovered:
            small_rect = self._small_trash_rect()
            if self._small_trash_hovered:
                btn_bg = QColor(224, 56, 70, 236)
                btn_rim = QColor(255, 255, 255, 140)
            else:
                btn_bg = QColor(18, 20, 28, 204)
                btn_rim = QColor(255, 255, 255, 76)
            painter.setPen(QPen(btn_rim, 1.0))
            painter.setBrush(btn_bg)
            painter.drawEllipse(small_rect)
            _paint_trash_icon(
                painter,
                small_rect.center().x(),
                small_rect.center().y(),
                scale=small_rect.width() / 28.5,
                color=QColor(250, 251, 255, 245),
            )

    @staticmethod
    def _paint_thumbnail_image(painter: QPainter, img: QImage, target: QRectF) -> None:
        iw, ih = float(img.width()), float(img.height())
        if iw <= 0 or ih <= 0:
            return
        img_aspect = iw / ih
        rect_aspect = target.width() / target.height()

        if img_aspect >= 1.0:
            # Landscape video: fill thumbnail nicely with gentle center crop
            if img_aspect > rect_aspect:
                draw_h = target.height()
                draw_w = draw_h * img_aspect
            else:
                draw_w = target.width()
                draw_h = draw_w / img_aspect
        else:
            # Portrait video: keep full frame centered on dark background
            draw_h = target.height()
            draw_w = draw_h * img_aspect

        dest = QRectF(
            target.center().x() - draw_w / 2.0,
            target.center().y() - draw_h / 2.0,
            draw_w,
            draw_h,
        )
        painter.drawImage(dest, img)

    @staticmethod
    def _paint_placeholder(painter: QPainter, target: QRectF) -> None:
        grad = QLinearGradient(target.topLeft(), target.bottomRight())
        grad.setColorAt(0.0, QColor(32, 35, 46))
        grad.setColorAt(1.0, QColor(18, 20, 28))
        painter.fillRect(target, grad)

        cx, cy = target.center().x(), target.center().y()
        tri = QPainterPath()
        tri.moveTo(cx - 8, cy - 11)
        tri.lineTo(cx + 12, cy)
        tri.lineTo(cx - 8, cy + 11)
        tri.closeSubpath()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 48))
        painter.drawPath(tri)


class LibraryPlaylistCard(LibraryVideoCard):
    """Playlist card with 2x2 video thumbnail collage and two-step trash deletion."""

    def __init__(
        self, playlist: LibraryPlaylist, card_width: int = CARD_W, parent=None
    ):
        dummy = LibraryVideo(
            key=playlist.key,
            path=playlist.path,
            title=playlist.name,
            mtime=playlist.mtime,
        )
        super().__init__(dummy, card_width=card_width, parent=parent)
        self.playlist = playlist
        self._collage_thumbs: list[QImage | None] = [None] * len(playlist.preview_paths)
        self._collage_gray: list[QImage | None] = [None] * len(playlist.preview_paths)
        self.setToolTip(str(playlist.path))

    def set_preview_thumbnail(self, slot: int, image: QImage | None) -> None:
        if (
            image is None
            or image.isNull()
            or not (0 <= slot < len(self._collage_thumbs))
        ):
            return
        self._collage_thumbs[slot] = image
        self._collage_gray[slot] = image.convertToFormat(
            QImage.Format.Format_Grayscale8
        )
        self.update()

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self._deleting:
            QWidget.mousePressEvent(self, event)
            return

        pos = event.position()
        if self._armed:
            if self._large_trash_rect().contains(pos):
                self.set_deleting(True)
                self.delete_confirmed.emit(self)
            else:
                self.set_armed(False)
            event.accept()
            return

        if self._small_trash_rect().contains(pos):
            self.set_armed(True)
            event.accept()
            return

        self.open_requested.emit(self.playlist)
        event.accept()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        card_rect = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        card_path = QPainterPath()
        card_path.addRoundedRect(card_rect, 10.0, 10.0)

        if self._armed:
            bg = QColor(24, 25, 30, 235)
            rim = QColor(220, 68, 82, 145)
        elif self._hovered:
            bg = QColor(36, 39, 48, 235)
            rim = QColor(255, 255, 255, 86)
        else:
            bg = QColor(26, 28, 36, 220)
            rim = QColor(255, 255, 255, 34)

        painter.fillPath(card_path, bg)
        painter.setPen(QPen(rim, 1.0))
        painter.drawPath(card_path)

        thumb_rect = self._thumb_rect()
        thumb_path = QPainterPath()
        thumb_path.addRoundedRect(thumb_rect, 7.0, 7.0)

        painter.save()
        painter.setClipPath(thumb_path)
        painter.fillRect(thumb_rect, QColor(14, 15, 20))

        images = self._collage_gray if self._armed else self._collage_thumbs
        loaded = [img for img in images if img is not None and not img.isNull()]
        if not loaded:
            self._paint_placeholder(painter, thumb_rect)
        elif len(loaded) == 1:
            self._paint_thumbnail_image(painter, loaded[0], thumb_rect)
        else:
            gap = 2.0
            half_w = (thumb_rect.width() - gap) / 2.0
            half_h = (thumb_rect.height() - gap) / 2.0
            slots = (
                QRectF(thumb_rect.left(), thumb_rect.top(), half_w, half_h),
                QRectF(
                    thumb_rect.left() + half_w + gap, thumb_rect.top(), half_w, half_h
                ),
                QRectF(
                    thumb_rect.left(), thumb_rect.top() + half_h + gap, half_w, half_h
                ),
                QRectF(
                    thumb_rect.left() + half_w + gap,
                    thumb_rect.top() + half_h + gap,
                    half_w,
                    half_h,
                ),
            )
            for idx, sub_rect in enumerate(slots):
                if idx < len(loaded):
                    painter.save()
                    painter.setClipRect(sub_rect)
                    self._paint_thumbnail_image(painter, loaded[idx], sub_rect)
                    painter.restore()
                else:
                    painter.fillRect(sub_rect, QColor(22, 24, 32))

        if self._armed:
            painter.fillRect(thumb_rect, QColor(10, 11, 16, 168))
        painter.restore()

        footer_top = thumb_rect.bottom() + (4 if self._footer_h < CARD_FOOTER_H else 6)
        title_h = 16 if self._footer_h < CARD_FOOTER_H else 20
        meta_h = 14 if self._footer_h < CARD_FOOTER_H else 16
        title_rect = QRectF(self._pad + 2, footer_top, self._thumb_w - 4, title_h)
        meta_rect = QRectF(
            self._pad + 2, footer_top + title_h, self._thumb_w - 4, meta_h
        )

        title_alpha = 115 if self._armed else 242
        meta_alpha = 85 if self._armed else 155

        painter.setFont(self._title_font)
        painter.setPen(QColor(244, 246, 252, title_alpha))
        elided_title = QFontMetrics(self._title_font).elidedText(
            self.playlist.name, Qt.TextElideMode.ElideRight, int(title_rect.width())
        )
        painter.drawText(
            title_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            elided_title,
        )

        videos_word = translate("Library", "videos")
        meta_txt = f"{self.playlist.video_count} {videos_word}"
        painter.setFont(self._meta_font)
        painter.setPen(QColor(200, 206, 222, meta_alpha))
        elided_meta = QFontMetrics(self._meta_font).elidedText(
            meta_txt, Qt.TextElideMode.ElideRight, int(meta_rect.width())
        )
        painter.drawText(
            meta_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            elided_meta,
        )

        if self._armed:
            large_rect = self._large_trash_rect()
            btn_color = QColor(235, 58, 72, 248 if self._large_trash_hovered else 224)
            painter.setPen(QPen(QColor(255, 255, 255, 130), 1.5))
            painter.setBrush(btn_color)
            painter.drawEllipse(large_rect)
            _paint_trash_icon(
                painter,
                large_rect.center().x(),
                large_rect.center().y(),
                scale=large_rect.width() / 29.0,
                color=QColor(255, 255, 255, 252),
            )
        elif self._hovered:
            small_rect = self._small_trash_rect()
            if self._small_trash_hovered:
                btn_bg = QColor(224, 56, 70, 236)
                btn_rim = QColor(255, 255, 255, 140)
            else:
                btn_bg = QColor(18, 20, 28, 204)
                btn_rim = QColor(255, 255, 255, 76)
            painter.setPen(QPen(btn_rim, 1.0))
            painter.setBrush(btn_bg)
            painter.drawEllipse(small_rect)
            _paint_trash_icon(
                painter,
                small_rect.center().x(),
                small_rect.center().y(),
                scale=small_rect.width() / 28.5,
                color=QColor(250, 251, 255, 245),
            )


class LibraryView(QWidget):
    """Default home view with Playlists (default) & All Videos tabs + Full Random."""

    is_empty_cell = True
    is_on_canvas = True

    video_open_requested = pyqtSignal(object)
    playlist_open_requested = pyqtSignal(object)
    random_all_requested = pyqtSignal(list)
    _thumb_ready = pyqtSignal(str, int, object)

    def __init__(self, parent=None):
        super().__init__(parent)

        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        take_canvas_color(self)

        self._active_tab = "playlists"
        self._user_picked_tab = False
        self._playlists: list[LibraryPlaylist] = []
        self._entries: list[LibraryVideo] = []
        self._cards: dict[str, LibraryVideoCard] = {}
        self._card_order: list[LibraryVideoCard] = []
        self._armed_card: LibraryVideoCard | None = None
        self._cols = 0
        self._fixed_cols = int(Settings().get("library/fixed_cols") or 0)
        self._card_width = max(
            MIN_CARD_W,
            min(MAX_CARD_W, int(Settings().get("library/card_width") or CARD_W)),
        )

        self._pool: ThreadPoolExecutor | None = None
        self._futures: dict[str, Future] = {}
        self._thumb_ready.connect(self._on_thumb_ready)

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # Header bar: Row 1 = Tabs + Full Random primary action; Row 2 = Grid view controls
        self._header = QWidget(self)
        header_vbox = QVBoxLayout(self._header)
        header_vbox.setContentsMargins(GRID_MARGIN, 16, GRID_MARGIN, 6)
        header_vbox.setSpacing(8)

        tab_style = (
            "QPushButton {"
            "  color: rgba(210, 214, 228, 195);"
            "  background: rgba(255, 255, 255, 16);"
            "  border: 1px solid rgba(255, 255, 255, 36);"
            "  border-radius: 6px;"
            "  padding: 5px 12px;"
            "  font-weight: bold;"
            "}"
            "QPushButton:hover {"
            "  background: rgba(255, 255, 255, 30);"
            "}"
            "QPushButton:checked {"
            "  color: rgba(255, 255, 255, 250);"
            "  background: rgba(255, 255, 255, 58);"
            "  border: 1px solid rgba(255, 255, 255, 120);"
            "}"
        )

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(8)

        self._tab_playlists_btn = QPushButton(
            translate("Library", "Playlists"), self._header
        )
        self._tab_playlists_btn.setCheckable(True)
        self._tab_playlists_btn.setChecked(True)
        self._tab_playlists_btn.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        self._tab_playlists_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._tab_playlists_btn.setStyleSheet(tab_style)
        self._tab_playlists_btn.clicked.connect(
            lambda: self._switch_tab("playlists", user_action=True)
        )
        top_row.addWidget(self._tab_playlists_btn)

        self._tab_videos_btn = QPushButton(
            translate("Library", "All Videos"), self._header
        )
        self._tab_videos_btn.setCheckable(True)
        self._tab_videos_btn.setChecked(False)
        self._tab_videos_btn.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        self._tab_videos_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._tab_videos_btn.setStyleSheet(tab_style)
        self._tab_videos_btn.clicked.connect(
            lambda: self._switch_tab("videos", user_action=True)
        )
        top_row.addWidget(self._tab_videos_btn)

        top_row.addStretch(1)

        self._random_all_btn = QPushButton(
            translate("Library", "Full Random"), self._header
        )
        self._random_all_btn.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        self._random_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._random_all_btn.setStyleSheet(
            "QPushButton {"
            "  color: rgba(255, 255, 255, 245);"
            "  background: rgba(59, 130, 246, 215);"
            "  border: 1px solid rgba(147, 197, 253, 125);"
            "  border-radius: 6px;"
            "  padding: 5px 14px;"
            "  font-weight: bold;"
            "}"
            "QPushButton:hover {"
            "  background: rgba(96, 165, 250, 238);"
            "}"
        )
        self._random_all_btn.clicked.connect(self._on_random_all_clicked)
        top_row.addWidget(self._random_all_btn)
        header_vbox.addLayout(top_row)

        view_row = QHBoxLayout()
        view_row.setContentsMargins(0, 0, 0, 0)
        view_row.setSpacing(8)

        self._cols3_btn = QPushButton(translate("Library", "3 per row"), self._header)
        self._cols3_btn.setCheckable(True)
        self._cols3_btn.setChecked(self._fixed_cols == 3)
        self._cols3_btn.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        self._cols3_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._cols3_btn.setStyleSheet(
            "QPushButton {"
            "  color: rgba(240, 242, 250, 220);"
            "  background: rgba(255, 255, 255, 22);"
            "  border: 1px solid rgba(255, 255, 255, 45);"
            "  border-radius: 6px;"
            "  padding: 4px 10px;"
            "}"
            "QPushButton:hover {"
            "  background: rgba(255, 255, 255, 38);"
            "}"
            "QPushButton:checked {"
            "  color: rgba(255, 255, 255, 248);"
            "  background: rgba(96, 165, 250, 120);"
            "  border: 1px solid rgba(147, 197, 253, 145);"
            "}"
        )
        self._cols3_btn.clicked.connect(self._on_toggle_cols3)
        view_row.addWidget(self._cols3_btn)

        self._refresh_btn = QPushButton(translate("Library", "Refresh"), self._header)
        self._refresh_btn.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        self._refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._refresh_btn.setStyleSheet(
            "QPushButton {"
            "  color: rgba(240, 242, 250, 220);"
            "  background: rgba(255, 255, 255, 22);"
            "  border: 1px solid rgba(255, 255, 255, 45);"
            "  border-radius: 6px;"
            "  padding: 4px 10px;"
            "}"
            "QPushButton:hover {"
            "  background: rgba(255, 255, 255, 38);"
            "}"
        )
        self._refresh_btn.clicked.connect(self.refresh)
        view_row.addWidget(self._refresh_btn)

        view_row.addStretch(1)

        self._hint_label = QLabel(
            translate("Library", "Ctrl+Wheel to zoom"),
            self._header,
        )
        self._hint_label.setStyleSheet("color: rgba(190, 196, 212, 155);")
        view_row.addWidget(self._hint_label)
        header_vbox.addLayout(view_row)

        root_layout.addWidget(self._header)

        # Scrollable responsive thumbnail grid
        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollArea > QWidget > QWidget { background: transparent; }"
        )

        self._grid_host = QWidget(self._scroll)
        self._grid_layout = QGridLayout(self._grid_host)
        self._grid_layout.setContentsMargins(GRID_MARGIN, 8, GRID_MARGIN, GRID_MARGIN)
        self._grid_layout.setHorizontalSpacing(GRID_SPACING)
        self._grid_layout.setVerticalSpacing(GRID_SPACING)
        self._grid_layout.setAlignment(
            Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft
        )
        self._scroll.setWidget(self._grid_host)
        self._scroll.viewport().installEventFilter(self)
        root_layout.addWidget(self._scroll, 1)

        # Empty fallback when no remembered videos exist yet
        self._empty_fallback = EmptyCell(
            message=translate("Main Window", "Drag and drop media files or URLs here"),
            parent=self,
        )
        root_layout.addWidget(self._empty_fallback, 1)

        # Drop indicator sits on top of everything during drag-and-drop
        self._drop_indicator = OverlayDropIndicator(parent=self)
        self._drop_indicator.hide()

        self._sync_empty_state()

    def minimumSizeHint(self):
        return QSize(0, 0)

    def set_drop_indicator(self, indicator: DropIndicator) -> None:
        self._drop_indicator.setGeometry(self.rect())
        self._drop_indicator.set_indicator(indicator)
        if indicator != DropIndicator.NONE:
            self._drop_indicator.show()
            self._drop_indicator.raise_()
        else:
            self._drop_indicator.hide()
        self._empty_fallback.set_drop_indicator(indicator)
        self.update()

    def refresh(self) -> None:
        self._playlists = discover_library_playlists()
        self._entries = discover_library_videos()

        # Default to Playlists tab when playlists exist; fall back to Videos if none
        if not self._user_picked_tab:
            self._active_tab = "playlists" if self._playlists else "videos"

        self._rebuild_active_tab()

    def _switch_tab(self, tab: str, *, user_action: bool = False) -> None:
        if user_action:
            self._user_picked_tab = True
        self._active_tab = tab
        self._rebuild_active_tab()

    def _rebuild_active_tab(self) -> None:
        self._cancel_pending_thumbs()
        self._clear_cards()

        self._tab_playlists_btn.setChecked(self._active_tab == "playlists")
        self._tab_videos_btn.setChecked(self._active_tab == "videos")

        card_w = self._effective_card_width()
        if self._active_tab == "playlists":
            for pl in self._playlists:
                card = LibraryPlaylistCard(
                    pl, card_width=card_w, parent=self._grid_host
                )
                card.open_requested.connect(self._on_playlist_open)
                card.armed_changed.connect(self._on_card_armed)
                card.delete_confirmed.connect(self._on_playlist_delete)
                self._cards[pl.key] = card
                self._card_order.append(card)
        else:
            for entry in self._entries:
                card = LibraryVideoCard(
                    entry, card_width=card_w, parent=self._grid_host
                )
                card.open_requested.connect(self._on_card_open)
                card.armed_changed.connect(self._on_card_armed)
                card.delete_confirmed.connect(self._on_card_delete)
                self._cards[entry.key] = card
                self._card_order.append(card)

        self._cols = 0
        self._relayout_cards()
        self._sync_empty_state()
        self._request_thumbnails()

    def cleanup(self) -> None:
        self._cancel_pending_thumbs()
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def hideEvent(self, event):
        self._disarm_all()
        self._cancel_pending_thumbs()
        super().hideEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._drop_indicator.setGeometry(self.rect())
        self._relayout_cards()

    def mousePressEvent(self, event):
        self._disarm_all()
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape and self._armed_card is not None:
            self._disarm_all()
            event.accept()
            return
        super().keyPressEvent(event)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange:
            take_canvas_color(self)

    def _sync_empty_state(self) -> None:
        has_any = bool(self._playlists or self._entries)
        has_cards = bool(self._card_order)
        self._header.setVisible(has_any)
        self._scroll.setVisible(has_cards)
        self._empty_fallback.setVisible(not has_cards)
        self._random_all_btn.setVisible(bool(self._entries))

        pl_label = translate("Library", "Playlists")
        vid_label = translate("Library", "All Videos")
        self._tab_playlists_btn.setText(f"{pl_label} ({len(self._playlists)})")
        self._tab_videos_btn.setText(f"{vid_label} ({len(self._entries)})")

    def _clear_cards(self) -> None:
        self._armed_card = None
        while self._grid_layout.count():
            item = self._grid_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self._cards.clear()
        self._card_order.clear()

    def eventFilter(self, obj, event):
        if obj is self._scroll.viewport() and event.type() == QEvent.Type.Wheel:
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                self._handle_zoom_wheel(event)
                return True
        return super().eventFilter(obj, event)

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self._handle_zoom_wheel(event)
            event.accept()
            return
        super().wheelEvent(event)

    def _handle_zoom_wheel(self, event) -> None:
        delta = event.angleDelta().y()
        if delta == 0:
            return
        step = ZOOM_STEP_PX if delta > 0 else -ZOOM_STEP_PX
        if self._fixed_cols > 0:
            # Start zooming smoothly from the current rendered card width
            self._card_width = self._effective_card_width()
            self._fixed_cols = 0
            self._cols3_btn.setChecked(False)
            Settings().set("library/fixed_cols", 0)
        new_w = max(MIN_CARD_W, min(MAX_CARD_W, self._card_width + step))
        if new_w != self._card_width:
            self._card_width = new_w
            Settings().set("library/card_width", self._card_width)
            self._cols = 0
            self._relayout_cards()

    def _on_random_all_clicked(self) -> None:
        if self._entries:
            self.random_all_requested.emit(list(self._entries))

    def _on_toggle_cols3(self, checked: bool) -> None:
        self._fixed_cols = 3 if checked else 0
        Settings().set("library/fixed_cols", self._fixed_cols)
        self._cols = 0
        self._relayout_cards()

    def _available_grid_width(self) -> int:
        viewport = self._scroll.viewport()
        raw_w = (
            viewport.width()
            if viewport is not None and viewport.width() > 0
            else self.width()
        )
        return max(120, raw_w - GRID_MARGIN * 2)

    def _effective_card_width(self) -> int:
        if self._fixed_cols > 0:
            avail = self._available_grid_width()
            cw = (avail - GRID_SPACING * (self._fixed_cols - 1)) // self._fixed_cols
            return max(MIN_CARD_W, min(MAX_CARD_W, cw))
        return self._card_width

    def _compute_columns(self) -> int:
        if self._fixed_cols > 0:
            return self._fixed_cols
        avail = self._available_grid_width()
        cw = self._effective_card_width()
        return max(1, (avail + GRID_SPACING) // (cw + GRID_SPACING))

    def _relayout_cards(self) -> None:
        if not self._card_order:
            return

        card_w = self._effective_card_width()
        cols = self._compute_columns()
        if (
            cols == self._cols
            and self._grid_layout.count() == len(self._card_order)
            and self._card_order[0]._card_w == card_w
        ):
            return

        self._cols = cols
        while self._grid_layout.count():
            self._grid_layout.takeAt(0)

        for idx, card in enumerate(self._card_order):
            if card._card_w != card_w:
                card.set_card_width(card_w)
            row, col = divmod(idx, cols)
            self._grid_layout.addWidget(card, row, col)
            card.show()

    def _disarm_all(self) -> None:
        if self._armed_card is not None:
            card, self._armed_card = self._armed_card, None
            card.set_armed(False)

    def _on_card_armed(self, card: LibraryVideoCard, armed: bool) -> None:
        if armed:
            if self._armed_card is not None and self._armed_card is not card:
                prev = self._armed_card
                self._armed_card = card
                prev.set_armed(False)
            else:
                self._armed_card = card
        elif self._armed_card is card:
            self._armed_card = None

    def _on_card_open(self, entry: LibraryVideo) -> None:
        self._disarm_all()
        self.video_open_requested.emit(entry.open_uri)

    def _on_playlist_open(self, playlist: LibraryPlaylist) -> None:
        self._disarm_all()
        self.playlist_open_requested.emit(playlist.path)

    def _on_playlist_delete(self, card: LibraryPlaylistCard) -> None:
        playlist = card.playlist

        def _done(is_gone: bool) -> None:
            if not is_gone:
                if playlist.key in self._cards:
                    card.set_deleting(False)
                    card.set_armed(False)
                return

            if self._armed_card is card:
                self._armed_card = None
            self._cards.pop(playlist.key, None)
            if card in self._card_order:
                self._card_order.remove(card)
            self._playlists = [p for p in self._playlists if p.key != playlist.key]
            card.hide()
            card.deleteLater()
            self._cols = 0
            self._relayout_cards()
            self._sync_empty_state()

        delete_library_playlist(playlist, _done)

    def _on_card_delete(self, card: LibraryVideoCard) -> None:
        entry = card.entry

        def _done(is_gone: bool) -> None:
            if not is_gone:
                if entry.key in self._cards:
                    card.set_deleting(False)
                    card.set_armed(False)
                return

            if self._armed_card is card:
                self._armed_card = None
            self._cards.pop(entry.key, None)
            if card in self._card_order:
                self._card_order.remove(card)
            self._entries = [e for e in self._entries if e.key != entry.key]
            card.hide()
            card.deleteLater()
            self._cols = 0
            self._relayout_cards()
            self._sync_empty_state()

        delete_library_video(entry, _done)

    def _request_thumbnails(self) -> None:
        if not self._card_order:
            return
        if self._pool is None:
            self._pool = ThreadPoolExecutor(
                max_workers=_THUMB_WORKERS, thread_name_prefix="lib-thumb"
            )
        for card in self._card_order:
            if isinstance(card, LibraryPlaylistCard):
                for slot, path in enumerate(card.playlist.preview_paths):
                    fkey = f"{card.playlist.key}:{slot}"
                    self._futures[fkey] = self._pool.submit(
                        self._load_thumb, card.playlist.key, slot, path
                    )
            else:
                key = card.entry.key
                path = card.entry.path
                self._futures[key] = self._pool.submit(self._load_thumb, key, -1, path)

    def _load_thumb(self, key: str, slot: int, path) -> None:
        img = extract_local_video_thumbnail(path, THUMB_WIDTH, THUMB_HEIGHT)
        if img is not None and not img.isNull():
            self._thumb_ready.emit(key, slot, img)

    def _on_thumb_ready(self, key: str, slot: int, image: QImage) -> None:
        fkey = f"{key}:{slot}" if slot >= 0 else key
        self._futures.pop(fkey, None)
        card = self._cards.get(key)
        if card is None:
            return
        if isinstance(card, LibraryPlaylistCard) and slot >= 0:
            card.set_preview_thumbnail(slot, image)
        else:
            card.set_thumbnail(image)

    def _cancel_pending_thumbs(self) -> None:
        for fut in self._futures.values():
            fut.cancel()
        self._futures.clear()
