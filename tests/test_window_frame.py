from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QPoint, QRect, Qt
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtWidgets import QApplication, QWidget

from gridplayer.params.static import VideoInitialState
from gridplayer.player.managers.window_frame import (
    WindowFrameManager,
    cursor_for_edges,
    edges_at,
)
from gridplayer.player.managers.window_state import WindowStateManager
from gridplayer.settings import Settings, _default_settings


@pytest.fixture(scope="module", autouse=True)
def _qapp():
    return QApplication.instance() or QApplication([])


def test_defaults_borderless_and_start_paused():
    assert _default_settings["player/frameless_window"] is True
    assert _default_settings["player/stay_on_top"] is True
    assert _default_settings["video_defaults/initial_state"] is VideoInitialState.PAUSED


def test_edges_at_and_cursors():
    window = QWidget()
    window.setGeometry(100, 100, 400, 300)

    assert edges_at(window, QPoint(102, 250)) == Qt.Edge.LeftEdge
    assert edges_at(window, QPoint(498, 250)) == Qt.Edge.RightEdge
    assert edges_at(window, QPoint(300, 102)) == Qt.Edge.TopEdge
    assert edges_at(window, QPoint(300, 398)) == Qt.Edge.BottomEdge
    assert edges_at(window, QPoint(108, 102)) == (Qt.Edge.LeftEdge | Qt.Edge.TopEdge)
    assert edges_at(window, QPoint(495, 392)) == (
        Qt.Edge.RightEdge | Qt.Edge.BottomEdge
    )
    assert edges_at(window, QPoint(250, 250)) == Qt.Edge(0)

    assert cursor_for_edges(Qt.Edge.LeftEdge) == Qt.CursorShape.SizeHorCursor
    assert cursor_for_edges(Qt.Edge.TopEdge) == Qt.CursorShape.SizeVerCursor
    assert (
        cursor_for_edges(Qt.Edge.LeftEdge | Qt.Edge.TopEdge)
        == Qt.CursorShape.SizeFDiagCursor
    )
    assert (
        cursor_for_edges(Qt.Edge.RightEdge | Qt.Edge.TopEdge)
        == Qt.CursorShape.SizeBDiagCursor
    )
    assert cursor_for_edges(Qt.Edge(0)) is None


def test_save_and_restore_last_window_geometry(monkeypatch):
    saved = {"player/last_window_geometry": ""}
    store = Settings()
    monkeypatch.setattr(
        store,
        "get",
        lambda key: saved.get(key, _default_settings[key]),
    )
    monkeypatch.setattr(store, "set", lambda key, val: saved.__setitem__(key, val))
    monkeypatch.setattr(
        WindowStateManager,
        "_rect_on_any_screen",
        staticmethod(lambda rect: rect.x() > -2000),
    )

    win1 = QWidget()
    win1.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    ctx1 = SimpleNamespace(is_tray_shown=False, commands=SimpleNamespace())
    mgr1 = WindowStateManager(context=ctx1, parent=win1)
    mgr1.init()
    assert bool(win1.windowFlags() & Qt.WindowType.FramelessWindowHint)

    win1.setGeometry(120, 80, 920, 640)
    win1.show()
    mgr1.save_last_window_geometry()
    assert saved["player/last_window_geometry"]

    win2 = QWidget()
    win2.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    ctx2 = SimpleNamespace(is_tray_shown=False, commands=SimpleNamespace())
    mgr2 = WindowStateManager(context=ctx2, parent=win2)
    mgr2.init()

    assert win2.geometry() == QRect(120, 80, 920, 640)
    win1.close()
    win2.close()


def test_restore_ignores_disconnected_offscreen_geometry(monkeypatch):
    saved = {
        "player/last_window_geometry": (
            '{"x": -9000, "y": -9000, "w": 800, "h": 600, "maximized": false}'
        )
    }
    store = Settings()
    monkeypatch.setattr(
        store,
        "get",
        lambda key: saved.get(key, _default_settings[key]),
    )
    monkeypatch.setattr(
        WindowStateManager,
        "_rect_on_any_screen",
        staticmethod(lambda _rect: False),
    )

    win = QWidget()
    ctx = SimpleNamespace(is_tray_shown=False, commands=SimpleNamespace())
    mgr = WindowStateManager(context=ctx, parent=win)
    mgr.init()

    assert win.geometry().x() != -9000
    win.close()


def test_frameless_edge_resize_and_alt_drag(mocker, monkeypatch):
    win = QWidget()
    win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    win.setWindowFlag(Qt.WindowType.FramelessWindowHint)
    win.setGeometry(100, 100, 500, 400)
    win.show()

    fake_handle = mocker.Mock()
    fake_handle.startSystemResize.return_value = True
    fake_handle.startSystemMove.return_value = True
    monkeypatch.setattr(win, "windowHandle", lambda: fake_handle)

    ctx = SimpleNamespace(video_blocks=[])
    mgr = WindowFrameManager(context=ctx, parent=win)

    # Edge press starts native resize
    monkeypatch.setattr(
        "gridplayer.player.managers.window_frame.QCursor.pos",
        lambda: QPoint(102, 250),
    )
    press_edge = QMouseEvent(
        QMouseEvent.Type.MouseButtonPress,
        QPoint(2, 150).toPointF(),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    assert mgr.mouse_press(press_edge) is True
    fake_handle.startSystemResize.assert_called_once_with(Qt.Edge.LeftEdge)

    # Alt + Left press starts native move
    monkeypatch.setattr(
        "gridplayer.player.managers.window_frame.QCursor.pos",
        lambda: QPoint(300, 250),
    )
    press_alt = QMouseEvent(
        QMouseEvent.Type.MouseButtonPress,
        QPoint(200, 150).toPointF(),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.AltModifier,
    )
    assert mgr.mouse_press(press_alt) is True
    fake_handle.startSystemMove.assert_called_once()

    win.close()


def test_top_right_window_controls_reveal_and_actions(monkeypatch):
    from PyQt6.QtCore import QEvent
    from PyQt6.QtGui import QMouseEvent

    from gridplayer.player.managers.window_frame import WindowFrameManager
    from gridplayer.widgets.window_controls import WindowControlsOverlay

    win = QWidget()
    win.setWindowFlags(Qt.WindowType.FramelessWindowHint)
    win.setGeometry(100, 100, 500, 360)
    win.show()

    ctx = SimpleNamespace(video_blocks=[], is_drag_ui=False)
    mgr = WindowFrameManager(context=ctx, parent=win)
    monkeypatch.setattr(
        "gridplayer.player.managers.window_frame.is_modal_open", lambda: False
    )

    # Initially hidden (not even created until hovered)
    assert mgr._controls is None

    # Hovering the top-right video's close button area (~22px inset) must NOT reveal it
    video_close_pos = win.mapToGlobal(QPoint(478, 22))
    monkeypatch.setattr(
        "gridplayer.player.managers.window_frame.QCursor.pos",
        lambda: video_close_pos,
    )
    move_inner = QMouseEvent(
        QEvent.Type.MouseMove,
        QPoint(478, 22).toPointF(),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    mgr.mouse_move(move_inner)
    assert mgr._controls is None

    # Moving to the very top-right rim/corner reveals minimalist window controls
    top_right = win.mapToGlobal(QPoint(480, 4))
    monkeypatch.setattr(
        "gridplayer.player.managers.window_frame.QCursor.pos",
        lambda: top_right,
    )
    move = QMouseEvent(
        QEvent.Type.MouseMove,
        QPoint(480, 4).toPointF(),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    mgr.mouse_move(move)
    assert isinstance(mgr._controls, WindowControlsOverlay)
    assert mgr._controls.isVisible()

    # Clicking maximize toggles maximized state, close closes window
    mgr._on_toggle_maximize()
    assert win.isMaximized()
    mgr._on_toggle_maximize()
    assert not win.isMaximized()

    mgr.cleanup()
    win.close()


def test_top_right_window_controls_stay_on_top_toggle(monkeypatch):
    from PyQt6.QtCore import QEvent
    from PyQt6.QtGui import QMouseEvent

    from gridplayer.player.managers.window_frame import WindowFrameManager
    from gridplayer.widgets.window_controls import WindowControlsOverlay

    win = QWidget()
    win.setWindowFlags(Qt.WindowType.FramelessWindowHint)
    win.setGeometry(100, 100, 500, 360)
    win.show()

    pinned = [True]

    class FakeCommands:
        @staticmethod
        def is_stay_on_top_available():
            return True

        @staticmethod
        def is_stay_on_top():
            return pinned[0]

        @staticmethod
        def stay_on_top():
            pinned[0] = not pinned[0]

    ctx = SimpleNamespace(video_blocks=[], is_drag_ui=False, commands=FakeCommands())
    mgr = WindowFrameManager(context=ctx, parent=win)
    monkeypatch.setattr(
        "gridplayer.player.managers.window_frame.is_modal_open", lambda: False
    )

    top_right = win.mapToGlobal(QPoint(480, 4))
    monkeypatch.setattr(
        "gridplayer.player.managers.window_frame.QCursor.pos",
        lambda: top_right,
    )
    move = QMouseEvent(
        QEvent.Type.MouseMove,
        QPoint(480, 4).toPointF(),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    mgr.mouse_move(move)

    controls = mgr._controls
    assert isinstance(controls, WindowControlsOverlay)
    assert "stay_on_top" in controls._button_rects
    assert controls.is_stay_on_top_state is True

    # Clicking the pin button toggles stay-on-top and updates pill state
    pin_center = controls._button_rects["stay_on_top"].center()
    press = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        pin_center,
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    release = QMouseEvent(
        QEvent.Type.MouseButtonRelease,
        pin_center,
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    controls.mousePressEvent(press)
    controls.mouseReleaseEvent(release)

    assert pinned[0] is False
    assert controls.is_stay_on_top_state is False

    mgr.cleanup()
    win.close()
