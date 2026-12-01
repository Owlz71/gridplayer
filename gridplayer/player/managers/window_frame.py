"""Borderless (frameless) window interaction: edge resize & smooth window drag.

When the player runs without a native title bar (`player/frameless_window`),
this manager restores full native window ergonomics via Qt 6's
`startSystemResize` and `startSystemMove`:

* Drag any outer edge or corner to resize the window (with native cursors).
* Drag the top strip of the window (not on a button), hold Alt + left-drag
  anywhere on the window, or drag empty background when no videos are open to
  move the window smoothly across monitors (including Windows Snap & unmaximize).
"""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QPoint, Qt
from PyQt6.QtGui import QCursor, QWindow
from PyQt6.QtWidgets import QAbstractButton, QApplication

from gridplayer.player.managers.base import ManagerBase
from gridplayer.utils.qt import is_modal_open
from gridplayer.widgets.video_overlay_buttons import OverlayButton
from gridplayer.widgets.video_overlay_elements import OverlayBar

# Outer grab zone around a frameless window for native resizing (in logical px)
EDGE_RESIZE_MARGIN = 6
CORNER_RESIZE_MARGIN = 12

# Top band (below top resize edge) that acts like a title bar for dragging
TOP_DRAG_HEIGHT = 34

# Minimum pointer movement before a top-strip press starts a window move
MOVE_DRAG_THRESHOLD = 4


def edges_at(window, global_pos: QPoint) -> Qt.Edge:
    """Which outer edges of `window` contain `global_pos`, or empty Qt.Edge(0)."""

    local = window.mapFromGlobal(global_pos)
    width = window.width()
    height = window.height()
    x, y = local.x(), local.y()

    if x < 0 or y < 0 or x >= width or y >= height:
        return Qt.Edge(0)

    edges = Qt.Edge(0)
    near_left = x < EDGE_RESIZE_MARGIN
    near_right = x >= width - EDGE_RESIZE_MARGIN
    near_top = y < EDGE_RESIZE_MARGIN
    near_bottom = y >= height - EDGE_RESIZE_MARGIN

    if near_left:
        edges |= Qt.Edge.LeftEdge
    elif near_right:
        edges |= Qt.Edge.RightEdge

    if near_top:
        edges |= Qt.Edge.TopEdge
    elif near_bottom:
        edges |= Qt.Edge.BottomEdge

    # Slightly widen corners so diagonal resizing is effortless
    if edges:
        if x < CORNER_RESIZE_MARGIN:
            edges |= Qt.Edge.LeftEdge
        elif x >= width - CORNER_RESIZE_MARGIN:
            edges |= Qt.Edge.RightEdge
        if y < CORNER_RESIZE_MARGIN:
            edges |= Qt.Edge.TopEdge
        elif y >= height - CORNER_RESIZE_MARGIN:
            edges |= Qt.Edge.BottomEdge

    return edges


def cursor_for_edges(edges: Qt.Edge) -> Qt.CursorShape | None:
    if not edges:
        return None

    has_left = bool(edges & Qt.Edge.LeftEdge)
    has_right = bool(edges & Qt.Edge.RightEdge)
    has_top = bool(edges & Qt.Edge.TopEdge)
    has_bottom = bool(edges & Qt.Edge.BottomEdge)

    if (has_left and has_top) or (has_right and has_bottom):
        return Qt.CursorShape.SizeFDiagCursor
    if (has_right and has_top) or (has_left and has_bottom):
        return Qt.CursorShape.SizeBDiagCursor
    if has_left or has_right:
        return Qt.CursorShape.SizeHorCursor
    if has_top or has_bottom:
        return Qt.CursorShape.SizeVerCursor

    return None


class WindowFrameManager(ManagerBase):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        self._cursor_shape: Qt.CursorShape | None = None
        self._drag_origin: QPoint | None = None

    @property
    def event_map(self):
        return {
            QEvent.Type.MouseMove: self.mouse_move,
            QEvent.Type.MouseButtonPress: self.mouse_press,
            QEvent.Type.MouseButtonRelease: self.mouse_release,
            QEvent.Type.Leave: self._clear_cursor,
            QEvent.Type.WindowDeactivate: self._reset,
        }

    def eventFilter(self, event_object, event) -> bool:
        if isinstance(event_object, QWindow):
            return False

        if not self._is_frameless_window():
            self._reset()
            return False

        if self._drag_origin is None and self.is_elsewhere(event_object):
            self._clear_cursor()
            return False

        return super().eventFilter(event_object, event)

    def _is_frameless_window(self) -> bool:
        window = self.parent()
        if window is None or not window.isVisible():
            return False
        return bool(window.windowFlags() & Qt.WindowType.FramelessWindowHint)

    def _can_resize(self) -> bool:
        window = self.parent()
        return (
            not window.isFullScreen()
            and not window.isMaximized()
            and not is_modal_open()
        )

    def _can_move(self) -> bool:
        window = self.parent()
        return not window.isFullScreen() and not is_modal_open()

    def _is_interactive_control_at(self, global_pos: QPoint) -> bool:
        widget = QApplication.widgetAt(global_pos)
        while widget is not None and widget is not self.parent():
            if isinstance(widget, (OverlayButton, OverlayBar, QAbstractButton)):
                return True
            widget = widget.parentWidget()

        blocks = getattr(self._ctx, "video_blocks", None)
        if blocks is not None:
            for block in blocks:
                overlay = getattr(block, "overlay", None)
                if overlay is not None and overlay.is_control_at(global_pos):
                    return True

        return False

    def _is_top_drag_zone(self, global_pos: QPoint) -> bool:
        window = self.parent()
        local = window.mapFromGlobal(global_pos)
        if local.x() < 0 or local.x() >= window.width():
            return False
        return 0 <= local.y() <= TOP_DRAG_HEIGHT

    def _is_empty_window(self) -> bool:
        blocks = getattr(self._ctx, "video_blocks", None)
        return blocks is not None and len(blocks) == 0

    def _set_cursor(self, shape: Qt.CursorShape | None):
        if shape == self._cursor_shape:
            return
        if self._cursor_shape is not None:
            QApplication.restoreOverrideCursor()
        self._cursor_shape = shape
        if shape is not None:
            QApplication.setOverrideCursor(shape)

    def _clear_cursor(self, _event=None):
        self._set_cursor(None)

    def _reset(self, _event=None):
        self._drag_origin = None
        self._clear_cursor()

    def mouse_press(self, event):
        if event.button() != Qt.MouseButton.LeftButton or not self._can_move():
            return False

        global_pos = QCursor.pos()
        window = self.parent()
        handle = window.windowHandle()

        # 1. Outer edge / corner resize
        if self._can_resize():
            edges = edges_at(window, global_pos)
            if edges and handle is not None:
                self._reset()
                if handle.startSystemResize(edges):
                    return True

        # 2. Alt + Left drag anywhere moves the window immediately
        if (
            event.modifiers() == Qt.KeyboardModifier.AltModifier
            and handle is not None
            and not self._is_interactive_control_at(global_pos)
        ):
            self._reset()
            if handle.startSystemMove():
                return True

        # 3. Top strip drag or empty canvas drag (starts move once dragged)
        if not self._is_interactive_control_at(global_pos) and (
            self._is_top_drag_zone(global_pos) or self._is_empty_window()
        ):
            self._drag_origin = global_pos

        return False

    def mouse_move(self, event):
        global_pos = QCursor.pos()
        window = self.parent()

        if self._drag_origin is not None:
            if not (event.buttons() & Qt.MouseButton.LeftButton):
                self._drag_origin = None
            elif (
                global_pos - self._drag_origin
            ).manhattanLength() >= MOVE_DRAG_THRESHOLD:
                self._drag_origin = None
                self._clear_cursor()
                handle = window.windowHandle()
                if handle is not None and handle.startSystemMove():
                    return True
            return False

        if event.buttons() == Qt.MouseButton.NoButton and self._can_resize():
            edges = edges_at(window, global_pos)
            self._set_cursor(cursor_for_edges(edges))
        else:
            self._clear_cursor()

        return False

    def mouse_release(self, _event):
        self._drag_origin = None
        return False
