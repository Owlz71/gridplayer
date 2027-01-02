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

from PyQt6.QtCore import QEvent, QPoint, Qt, QTimer
from PyQt6.QtGui import QCursor, QWindow
from PyQt6.QtWidgets import QAbstractButton, QAbstractSlider, QApplication

from gridplayer.params import env
from gridplayer.player.managers.base import ManagerBase
from gridplayer.utils.qt import is_modal_open
from gridplayer.utils.win32_window import is_window_fullscreen
from gridplayer.widgets.video_overlay_buttons import OverlayButton
from gridplayer.widgets.video_overlay_elements import OverlayBar
from gridplayer.widgets.window_controls import WindowControlsOverlay

# Outer grab zone around a frameless window for native resizing (in logical px)
EDGE_RESIZE_MARGIN = 6
CORNER_RESIZE_MARGIN = 12

# Top band (below top resize edge) that acts like a title bar for dragging
TOP_DRAG_HEIGHT = 34

# Minimum pointer movement before a top-strip press starts a window move
MOVE_DRAG_THRESHOLD = 4

# Top-right very-edge corner trigger zone so hovering a video's close button
# (~10..33px inset) never triggers the window controls by accident.
TOP_RIGHT_EDGE_THICKNESS = 8
TOP_RIGHT_EDGE_WIDTH = 210
TOP_RIGHT_EDGE_WIDTH_COMPACT = 178
TOP_RIGHT_EDGE_HEIGHT = 38
CONTROLS_HIDE_DELAY_MS = 140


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
        self._controls: WindowControlsOverlay | None = None

        self._controls_hide_timer = QTimer(self)
        self._controls_hide_timer.setSingleShot(True)
        self._controls_hide_timer.setInterval(CONTROLS_HIDE_DELAY_MS)
        self._controls_hide_timer.timeout.connect(self._maybe_conceal_controls)

    @property
    def event_map(self):
        return {
            QEvent.Type.MouseMove: self.mouse_move,
            QEvent.Type.MouseButtonPress: self.mouse_press,
            QEvent.Type.MouseButtonRelease: self.mouse_release,
            QEvent.Type.Leave: self._on_leave,
            QEvent.Type.WindowDeactivate: self._reset,
        }

    def eventFilter(self, event_object, event) -> bool:
        if isinstance(event_object, QWindow):
            return False

        etype = event.type()
        window = self.parent()
        if event_object is window:
            if etype in (QEvent.Type.Move, QEvent.Type.Resize):
                self._reposition_controls()
            elif etype == QEvent.Type.WindowStateChange:
                self._sync_controls_state()
                if window.isMinimized():
                    self._conceal_controls(immediate=True)
            elif etype == QEvent.Type.Hide:
                self._conceal_controls(immediate=True)

        if etype not in self.event_map:
            return False

        if self._controls is not None and event_object is self._controls:
            if etype == QEvent.Type.MouseMove:
                self._controls_hide_timer.stop()
                self._clear_cursor()
            return False

        is_frameless = self._is_frameless_window()
        if not is_frameless:
            self._clear_cursor()
            self._drag_origin = None
            if (
                etype == QEvent.Type.MouseMove
                and self._should_offer_controls()
                and not self.is_elsewhere(event_object)
            ):
                self._update_controls_hover(QCursor.pos())
            elif not self._should_offer_controls():
                self._conceal_controls(immediate=True)
            return False

        if self._drag_origin is None and self.is_elsewhere(event_object):
            self._clear_cursor()
            return False

        return super().eventFilter(event_object, event)

    def cleanup(self) -> None:
        self._reset()
        if self._controls is not None:
            self._controls.conceal(immediate=True)
            self._controls.deleteLater()
            self._controls = None

    def _is_frameless_window(self) -> bool:
        window = self.parent()
        if window is None or not window.isVisible():
            return False
        return bool(window.windowFlags() & Qt.WindowType.FramelessWindowHint)

    def _should_offer_controls(self) -> bool:
        window = self.parent()
        if window is None or not window.isVisible() or window.isMinimized():
            return False
        if is_modal_open() or getattr(self._ctx, "is_drag_ui", False):
            return False
        return self._is_frameless_window() or is_window_fullscreen(window)

    def _ensure_controls(self) -> WindowControlsOverlay:
        if self._controls is None:
            controls = WindowControlsOverlay(
                self.parent(), show_stay_on_top=self._is_stay_on_top_available()
            )
            controls.auto_slideshow_clicked.connect(self._on_toggle_auto_slideshow)
            controls.slideshow_clicked.connect(self._on_toggle_slideshow)
            controls.stay_on_top_clicked.connect(self._on_toggle_stay_on_top)
            controls.minimize_clicked.connect(self._on_minimize)
            controls.maximize_clicked.connect(self._on_toggle_maximize)
            controls.close_clicked.connect(self._on_close)
            controls.pointer_entered.connect(self._on_controls_entered)
            controls.pointer_left.connect(self._on_controls_left)
            self._controls = controls
        return self._controls

    def _is_stay_on_top_available(self) -> bool:
        commands = getattr(self._ctx, "commands", None)
        if commands is not None and hasattr(commands, "is_stay_on_top_available"):
            return bool(commands.is_stay_on_top_available())
        return not env.IS_LINUX

    def _is_stay_on_top(self) -> bool:
        commands = getattr(self._ctx, "commands", None)
        if commands is not None and hasattr(commands, "is_stay_on_top"):
            return bool(commands.is_stay_on_top())
        return False

    def _is_auto_slideshow(self) -> bool:
        commands = getattr(self._ctx, "commands", None)
        if commands is not None and hasattr(commands, "is_auto_slideshow_mode"):
            return bool(commands.is_auto_slideshow_mode())
        return False

    def _auto_slideshow_status_text(self) -> str:
        commands = getattr(self._ctx, "commands", None)
        if commands is not None and hasattr(commands, "auto_slideshow_status_text"):
            return str(commands.auto_slideshow_status_text() or "")
        return ""

    def _on_toggle_auto_slideshow(self) -> None:
        commands = getattr(self._ctx, "commands", None)
        if commands is not None and hasattr(commands, "toggle_auto_slideshow"):
            commands.toggle_auto_slideshow()
        self._sync_controls_state()

    def _is_slideshow(self) -> bool:
        commands = getattr(self._ctx, "commands", None)
        if commands is not None and hasattr(commands, "is_slideshow_mode"):
            return bool(commands.is_slideshow_mode())
        return False

    def _is_slideshow_pinned(self) -> bool:
        commands = getattr(self._ctx, "commands", None)
        if commands is not None and hasattr(commands, "is_slideshow_pinned"):
            return bool(commands.is_slideshow_pinned())
        return False

    def _on_toggle_slideshow(self) -> None:
        commands = getattr(self._ctx, "commands", None)
        if commands is not None and hasattr(commands, "toggle_slideshow"):
            commands.toggle_slideshow()
        self._sync_controls_state()

    def sync_controls_state(self, *_) -> None:
        self._sync_controls_state()

    def _on_toggle_stay_on_top(self) -> None:
        commands = getattr(self._ctx, "commands", None)
        if commands is not None and hasattr(commands, "stay_on_top"):
            commands.stay_on_top()
        self._sync_controls_state()

    def _is_top_right_hotspot(self, global_pos: QPoint) -> bool:
        window = self.parent()
        if window is None:
            return False
        local = window.mapFromGlobal(global_pos)
        if local.x() < 0 or local.y() < 0:
            return False
        width = window.width()
        height = window.height()
        if local.x() >= width or local.y() >= height:
            return False
        edge_width = (
            TOP_RIGHT_EDGE_WIDTH
            if self._is_stay_on_top_available()
            else TOP_RIGHT_EDGE_WIDTH_COMPACT
        )
        in_top_rim = (
            local.y() <= TOP_RIGHT_EDGE_THICKNESS and local.x() >= width - edge_width
        )
        in_right_rim = (
            local.x() >= width - TOP_RIGHT_EDGE_THICKNESS
            and local.y() <= TOP_RIGHT_EDGE_HEIGHT
        )
        return in_top_rim or in_right_rim

    def _is_over_controls(self, global_pos: QPoint) -> bool:
        return self._controls is not None and self._controls.contains_global(global_pos)

    def _update_controls_hover(self, global_pos: QPoint) -> None:
        if not self._should_offer_controls() or self._drag_origin is not None:
            self._conceal_controls(immediate=True)
            return

        if self._is_top_right_hotspot(global_pos) or self._is_over_controls(global_pos):
            self._controls_hide_timer.stop()
            controls = self._ensure_controls()
            self._sync_controls_state()
            controls.reveal()
        elif self._controls is not None and self._controls.isVisible():
            if not self._controls_hide_timer.isActive():
                self._controls_hide_timer.start()

    def _on_controls_entered(self) -> None:
        self._controls_hide_timer.stop()
        self._clear_cursor()

    def _on_controls_left(self) -> None:
        if self._controls is not None and self._controls.isVisible():
            self._controls_hide_timer.start()

    def _maybe_conceal_controls(self) -> None:
        pos = QCursor.pos()
        if self._should_offer_controls() and (
            self._is_top_right_hotspot(pos) or self._is_over_controls(pos)
        ):
            return
        self._conceal_controls()

    def _conceal_controls(self, *, immediate: bool = False) -> None:
        self._controls_hide_timer.stop()
        if self._controls is not None:
            self._controls.conceal(immediate=immediate)

    def _reposition_controls(self) -> None:
        if self._controls is not None and self._controls.isVisible():
            self._sync_controls_state()

    def _sync_controls_state(self) -> None:
        window = self.parent()
        if self._controls is None or window is None:
            return
        self._controls.set_maximized_state(
            window.isMaximized() or is_window_fullscreen(window)
        )
        self._controls.set_stay_on_top_state(self._is_stay_on_top())
        self._controls.set_auto_slideshow_state(
            self._is_auto_slideshow(), self._auto_slideshow_status_text()
        )
        self._controls.set_slideshow_state(
            self._is_slideshow(), self._is_slideshow_pinned()
        )
        if self._controls.isVisible():
            self._controls.reposition()

    def _on_minimize(self) -> None:
        window = self.parent()
        if window is None:
            return
        self._conceal_controls(immediate=True)
        window.showMinimized()

    def _on_toggle_maximize(self) -> None:
        window = self.parent()
        if window is None:
            return
        if is_window_fullscreen(window):
            commands = getattr(self._ctx, "commands", None)
            if commands is not None and hasattr(commands, "fullscreen"):
                commands.fullscreen()
            else:
                window.showNormal()
        elif window.isMaximized():
            window.showNormal()
        else:
            window.showMaximized()
        self._sync_controls_state()

    def _on_close(self) -> None:
        window = self.parent()
        if window is None:
            return
        self._conceal_controls(immediate=True)
        window.close()

    def _on_leave(self, _event=None) -> None:
        self._clear_cursor()
        if self._controls is not None and self._controls.isVisible():
            self._controls_hide_timer.start()

    def _can_resize(self) -> bool:
        window = self.parent()
        return (
            not is_window_fullscreen(window)
            and not window.isMaximized()
            and not is_modal_open()
        )

    def _can_move(self) -> bool:
        window = self.parent()
        return not is_window_fullscreen(window) and not is_modal_open()

    def _is_interactive_control_at(self, global_pos: QPoint) -> bool:
        if self._is_over_controls(global_pos):
            return True

        widget = QApplication.widgetAt(global_pos)
        while widget is not None and widget is not self.parent():
            if isinstance(
                widget, (OverlayButton, OverlayBar, QAbstractButton, QAbstractSlider)
            ) or getattr(widget, "is_interactive_card", False):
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
        self._conceal_controls(immediate=True)

    def mouse_press(self, event):
        if event.button() != Qt.MouseButton.LeftButton or not self._can_move():
            return False

        global_pos = QCursor.pos()
        if self._is_over_controls(global_pos):
            return False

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
                self._conceal_controls(immediate=True)
                handle = window.windowHandle()
                if handle is not None and handle.startSystemMove():
                    return True
            return False

        if event.buttons() == Qt.MouseButton.NoButton:
            self._update_controls_hover(global_pos)
            if self._is_over_controls(global_pos):
                self._clear_cursor()
            elif self._can_resize():
                edges = edges_at(window, global_pos)
                self._set_cursor(cursor_for_edges(edges))
            else:
                self._clear_cursor()
        else:
            self._clear_cursor()

        return False

    def mouse_release(self, _event):
        self._drag_origin = None
        return False
