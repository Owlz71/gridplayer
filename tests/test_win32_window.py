import sys

import pytest
from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QApplication, QDialog, QWidget

from gridplayer.utils.qt import CAPTION_AS_BACKGROUND

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows' DWM")


@pytest.fixture
def win32_window(mocker):
    from gridplayer.utils import win32_window

    mocker.patch.object(win32_window, "_is_windows_11", return_value=True)
    mocker.patch.object(win32_window, "_load_dwmapi")
    mocker.patch.object(win32_window, "_dwm_set")
    return win32_window


def _caption(win32_window):
    return [
        c.args[2]
        for c in win32_window._dwm_set.call_args_list
        if c.args[1] == win32_window._DWMWA_CAPTION_COLOR
    ]


def _player_window():
    widget = QWidget()
    widget.setProperty(CAPTION_AS_BACKGROUND, True)
    return widget


def test_nothing_before_windows_11(mocker, win32_window):
    mocker.patch.object(win32_window, "_is_windows_11", return_value=False)

    win32_window.apply_native_background(QWidget())

    win32_window._dwm_set.assert_not_called()


@pytest.mark.parametrize(
    "flags",
    [
        Qt.WindowType.Popup,
        Qt.WindowType.ToolTip,
        Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint,
    ],
)
def test_nothing_for_a_window_without_a_title_bar(win32_window, flags):
    win32_window.apply_native_background(QWidget(None, flags))

    win32_window._dwm_set.assert_not_called()


def test_a_dialogs_title_bar_stands_apart(mocker, win32_window):
    mocker.patch.object(
        win32_window,
        "current_colors",
        return_value={"caption": "#123456", "border": "#000000"},
    )

    win32_window.apply_native_background(QDialog())

    assert _caption(win32_window) == [0x563412]


def test_the_players_of_the_application_palette(mocker, win32_window):
    """Not the window's own, which takes the new theme's only in an event
    yet to come."""

    widget = _player_window()
    app_palette = QPalette(QApplication.palette(widget))
    app_palette.setColor(widget.backgroundRole(), QColor(0x11, 0x22, 0x33))
    mocker.patch.object(win32_window.QApplication, "palette", return_value=app_palette)

    win32_window.apply_native_background(widget)

    assert _caption(win32_window) == [0x332211]


def test_the_players_of_a_palette_of_its_own(win32_window):
    widget = _player_window()
    own = QPalette(widget.palette())
    own.setColor(widget.backgroundRole(), QColor(0x44, 0x55, 0x66))
    widget.setPalette(own)

    win32_window.apply_native_background(widget)

    assert _caption(win32_window) == [0x665544]


def test_coloured_as_a_window_is_shown(mocker, win32_window):
    apply = mocker.patch.object(win32_window, "apply_native_background")
    title_bars = win32_window._TitleBars()
    window = QDialog()
    child = QWidget(window)
    shown = QEvent(QEvent.Type.Show)

    title_bars.eventFilter(child, shown)
    title_bars.eventFilter(window, QEvent(QEvent.Type.Resize))
    apply.assert_not_called()

    title_bars.eventFilter(window, shown)
    apply.assert_called_once_with(window)


def _set(win32_window, attribute):
    return [
        c.args[2]
        for c in win32_window._dwm_set.call_args_list
        if c.args[1] == attribute
    ]


@pytest.mark.parametrize(
    ("background", "text", "is_dark"),
    [("#ffffff", 0x000000, 0), ("#f5e6a0", 0x000000, 0), ("#1e3a5f", 0xFFFFFF, 1)],
)
def test_the_players_title_and_buttons_read_on_it(
    win32_window, background, text, is_dark
):
    """Its background may be a colour picked, light in the dark scheme."""

    widget = _player_window()
    own = QPalette()
    own.setColor(widget.backgroundRole(), QColor(background))
    widget.setPalette(own)

    win32_window.apply_native_background(widget)

    assert _set(win32_window, win32_window._DWMWA_TEXT_COLOR) == [text]
    assert _set(win32_window, win32_window._DWMWA_USE_IMMERSIVE_DARK_MODE) == [is_dark]


def test_a_dialogs_title_and_buttons_left_to_qt(win32_window):
    win32_window.apply_native_background(QDialog())

    assert _set(win32_window, win32_window._DWMWA_TEXT_COLOR) == []
    assert _set(win32_window, win32_window._DWMWA_USE_IMMERSIVE_DARK_MODE) == []


def test_the_players_left_in_the_themes_colour(mocker, monkeypatch, win32_window):
    """With "Keep title bar in theme color": the application's palette, not
    the colour picked for the window's background."""

    from gridplayer.widgets import canvas

    monkeypatch.setattr(canvas, "_is_title_bar_themed", True)
    widget = _player_window()
    own = QPalette()
    own.setColor(widget.backgroundRole(), QColor("#ffffff"))
    widget.setPalette(own)
    app_palette = QPalette(QApplication.palette(widget))
    app_palette.setColor(widget.backgroundRole(), QColor(0x44, 0x44, 0x44))
    mocker.patch.object(win32_window.QApplication, "palette", return_value=app_palette)

    win32_window.apply_native_background(widget)

    assert _caption(win32_window) == [0x444444]
    # the title read on that, not on the white below it
    assert _set(win32_window, win32_window._DWMWA_TEXT_COLOR) == [0xFFFFFF]


def test_set_window_topmost_calls_set_window_pos(mocker, win32_window):
    fake_user32 = mocker.Mock()
    mocker.patch.object(win32_window, "_load_user32")
    mocker.patch.object(win32_window, "_user32", fake_user32)
    mocker.patch.object(
        win32_window.QGuiApplication, "platformName", return_value="windows"
    )
    widget = QWidget()
    widget.winId()

    win32_window.set_window_topmost(widget, True)
    win32_window.set_window_topmost(widget, False)

    assert fake_user32.SetWindowPos.call_count == 2
    assert (
        fake_user32.SetWindowPos.call_args_list[0].args[1] is win32_window._HWND_TOPMOST
    )
    assert (
        fake_user32.SetWindowPos.call_args_list[1].args[1]
        is win32_window._HWND_NOTOPMOST
    )
    assert (
        fake_user32.SetWindowPos.call_args_list[0].args[6] & win32_window._SWP_NOREDRAW
    )


def test_set_window_topmost_skips_when_already_topmost_without_taskbar(
    mocker, win32_window
):
    fake_user32 = mocker.Mock()
    fake_user32.GetWindowLongPtrW.return_value = win32_window._WS_EX_TOPMOST
    fake_user32.GetWindow.return_value = 0
    mocker.patch.object(win32_window, "_load_user32")
    mocker.patch.object(win32_window, "_user32", fake_user32)
    mocker.patch.object(
        win32_window.QGuiApplication, "platformName", return_value="windows"
    )
    widget = QWidget()
    widget.winId()

    win32_window.set_window_topmost(widget, True)

    fake_user32.SetWindowPos.assert_not_called()


def test_set_window_topmost_reasserts_when_secondary_taskbar_above(
    mocker, win32_window
):
    fake_user32 = mocker.Mock()
    fake_user32.GetWindowLongPtrW.return_value = win32_window._WS_EX_TOPMOST
    mocker.patch.object(win32_window, "_load_user32")
    mocker.patch.object(win32_window, "_user32", fake_user32)
    mocker.patch.object(win32_window, "_is_taskbar_above", return_value=True)
    mocker.patch.object(
        win32_window.QGuiApplication, "platformName", return_value="windows"
    )
    widget = QWidget()
    widget.winId()

    win32_window.set_window_topmost(widget, True)

    fake_user32.SetWindowPos.assert_called_once()


def test_apply_fullscreen_stability_toggles_ws_border(mocker, win32_window):
    fake_user32 = mocker.Mock()
    fake_user32.GetWindowLongPtrW.return_value = 0x86000000
    mocker.patch.object(win32_window, "_load_user32")
    mocker.patch.object(win32_window, "_user32", fake_user32)
    mocker.patch.object(
        win32_window.QGuiApplication, "platformName", return_value="windows"
    )

    widget = QWidget()
    widget.setWindowFlag(Qt.WindowType.FramelessWindowHint)
    widget.winId()
    mocker.patch.object(widget, "isFullScreen", return_value=True)

    win32_window.apply_fullscreen_stability(widget)

    expected_style = 0x86000000 | win32_window._WS_BORDER
    assert fake_user32.SetWindowLongPtrW.call_args.args[2] == expected_style
    fake_user32.SetWindowPos.assert_called_once()


def test_apply_frameless_corners_caches_and_clears_border_in_fullscreen(
    mocker, win32_window
):
    mocker.patch.object(win32_window, "apply_fullscreen_stability")
    mocker.patch.object(
        win32_window.QGuiApplication, "platformName", return_value="windows"
    )
    widget = QWidget()
    widget.setWindowFlag(Qt.WindowType.FramelessWindowHint)
    widget.winId()
    mocker.patch.object(widget, "isFullScreen", return_value=True)

    win32_window.apply_frameless_corners(widget)
    first_count = win32_window._dwm_set.call_count
    win32_window.apply_frameless_corners(widget)

    assert win32_window._dwm_set.call_count == first_count
    assert _set(win32_window, win32_window._DWMWA_BORDER_COLOR) == [
        win32_window._DWMWA_COLOR_NONE
    ]


def test_should_window_be_topmost_rules(mocker, win32_window):
    fake_user32 = mocker.Mock()
    mocker.patch.object(win32_window, "_load_user32")
    mocker.patch.object(win32_window, "_user32", fake_user32)
    mocker.patch.object(
        win32_window.QGuiApplication, "platformName", return_value="windows"
    )

    widget = QWidget()
    widget.winId()
    is_fs = [False]
    mocker.patch.object(widget, "isFullScreen", side_effect=lambda: is_fs[0])

    # Always topmost when stay_on_top=True
    assert win32_window.should_window_be_topmost(widget, True) is True

    # Non-topmost mode: stays above taskbar while our app is the foreground window
    fake_user32.GetForegroundWindow.return_value = 9999
    mocker.patch.object(
        win32_window, "_window_pid", return_value=win32_window.os.getpid()
    )
    assert win32_window.should_window_be_topmost(widget, False) is True

    # Non-topmost mode: drops topmost when user switches to another app (windowed)
    mocker.patch.object(win32_window, "_window_pid", return_value=999999)
    fake_user32.GetAncestor.return_value = 12345
    assert win32_window.should_window_be_topmost(widget, False) is False

    # Non-topmost fullscreen on secondary monitor stays above its taskbar
    # while user works on a different monitor
    is_fs[0] = True
    fake_user32.MonitorFromWindow.side_effect = [111, 222]
    assert win32_window.should_window_be_topmost(widget, False) is True

    # Non-topmost fullscreen yields when foreground is on the SAME monitor
    fake_user32.MonitorFromWindow.side_effect = [222, 222]
    assert win32_window.should_window_be_topmost(widget, False) is False


def test_set_window_topmost_false_tucks_behind_non_topmost_foreground(
    mocker, win32_window
):
    fake_user32 = mocker.Mock()
    fake_user32.GetWindowLongPtrW.side_effect = [
        win32_window._WS_EX_TOPMOST,  # own window currently topmost
        0,  # foreign foreground window is non-topmost
    ]
    fake_user32.GetForegroundWindow.return_value = 424242
    mocker.patch.object(win32_window, "_load_user32")
    mocker.patch.object(win32_window, "_user32", fake_user32)
    mocker.patch.object(win32_window, "_window_pid", return_value=999999)
    mocker.patch.object(
        win32_window.QGuiApplication, "platformName", return_value="windows"
    )

    widget = QWidget()
    widget.winId()

    win32_window.set_window_topmost(widget, False)

    assert fake_user32.SetWindowPos.call_count == 2
    assert (
        fake_user32.SetWindowPos.call_args_list[0].args[1]
        is win32_window._HWND_NOTOPMOST
    )
    assert fake_user32.SetWindowPos.call_args_list[1].args[1].value == 424242


def test_calc_borderless_fullscreen_rect_picks_outer_edge(win32_window):
    # Side-by-side dual monitors: bottom edge is free -> +1px at bottom
    primary = (0, 0, 1920, 1080)
    secondary = (1920, 0, 4480, 1440)
    assert win32_window.calc_borderless_fullscreen_rect(
        secondary, [primary, secondary]
    ) == (1920, 0, 2560, 1441)

    # Secondary stacked above primary: bottom touches primary -> +1px at top
    top_mon = (0, -1080, 1920, 0)
    assert win32_window.calc_borderless_fullscreen_rect(
        top_mon, [primary, top_mon]
    ) == (0, -1081, 1920, 1081)


def test_is_taskbar_above_ignores_other_monitor_taskbar(mocker, win32_window):
    fake_user32 = mocker.Mock()
    mocker.patch.object(win32_window, "_user32", fake_user32)
    fake_user32.GetWindow.side_effect = [1001, 0]

    def _class_name(_hwnd, buf, _size):
        buf.value = "Shell_TrayWnd"
        return len("Shell_TrayWnd")

    fake_user32.GetClassNameW.side_effect = _class_name
    # Own window on monitor 2, primary taskbar on monitor 1 -> ignored
    fake_user32.MonitorFromWindow.side_effect = [222, 111]
    assert win32_window._is_taskbar_above(win32_window.wintypes.HWND(500)) is False

    # Secondary taskbar on same monitor 2 -> detected
    fake_user32.GetWindow.side_effect = [1002, 0]
    fake_user32.MonitorFromWindow.side_effect = [222, 222]
    assert win32_window._is_taskbar_above(win32_window.wintypes.HWND(500)) is True


def test_is_window_fullscreen_tracks_borderless_property(win32_window):
    widget = QWidget()
    assert win32_window.is_window_fullscreen(widget) is False
    widget.setProperty(win32_window.BORDERLESS_FULLSCREEN_PROP, True)
    assert win32_window.is_window_fullscreen(widget) is True
