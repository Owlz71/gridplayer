"""Windows 11: the windows' title bars and borders in the theme's colours.

The player's title bar is its background, the videos below it; a dialog's
stands apart from what it holds. Light or dark title bar text and buttons
are Qt's: it marks every window dark or light by the colour scheme it is
told (theme._tell_qt_the_scheme). Not the player's: its background may be
a colour picked of the other kind (widgets/canvas.py), so its title and
buttons go by that.
"""

from __future__ import annotations

import ctypes
import os
import uuid
from ctypes import wintypes

from PyQt6.QtCore import QEvent, QObject, Qt
from PyQt6.QtGui import QColor, QGuiApplication
from PyQt6.QtWidgets import QApplication, QWidget

from gridplayer.params import env
from gridplayer.params.theme import current_colors
from gridplayer.utils.qt import CAPTION_AS_BACKGROUND
from gridplayer.widgets.canvas import WHITE, is_title_bar_themed, text_color_on

_DWMWA_USE_IMMERSIVE_DARK_MODE = 20
_DWMWA_WINDOW_CORNER_PREFERENCE = 33
_DWMWA_CAPTION_COLOR = 35
_DWMWA_TEXT_COLOR = 36
_DWMWA_BORDER_COLOR = 34
_DWMWA_SYSTEMBACKDROP_TYPE = 38
_DWMWA_COLOR_NONE = 0xFFFFFFFE
_DWMSBT_NONE = 1
_DWMWCP_DONOTROUND = 1
_DWMWCP_ROUND = 2

_GWL_STYLE = -16
_GWL_EXSTYLE = -20
_WS_BORDER = 0x00800000
_WS_EX_TOPMOST = 0x00000008
_GW_HWNDPREV = 3
_GA_ROOT = 2
_MONITOR_DEFAULTTONEAREST = 2
BORDERLESS_FULLSCREEN_PROP = "_gp_borderless_fullscreen"

_HWND_TOPMOST = ctypes.c_void_p(-1)
_HWND_NOTOPMOST = ctypes.c_void_p(-2)
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_NOREDRAW = 0x0008
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020

_TASKBAR_CLASSES = frozenset({"Shell_TrayWnd", "Shell_SecondaryTrayWnd"})
_MAX_ZORDER_WALK = 64

_CLSCTX_INPROC_SERVER = 1
_CLSID_TASKBAR_LIST = "56fdf344-fd6d-11d0-958a-006097c9a090"
_IID_TASKBAR_LIST2 = "602d4995-b13a-429b-a66e-1935e44f4317"
_VTBL_HRINIT = 3
_VTBL_MARK_FULLSCREEN = 8

# the kinds of window with a title bar, unless frameless
_TITLED = frozenset({Qt.WindowType.Window, Qt.WindowType.Dialog, Qt.WindowType.Tool})

_dwmapi = None
_user32 = None
_kernel32 = None
_taskbar_list2 = False
_process_priority_bg: bool | None = None

_NORMAL_PRIORITY_CLASS = 0x00000020
_BELOW_NORMAL_PRIORITY_CLASS = 0x00004000


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def of(cls, text: str) -> _GUID:
        return cls.from_buffer_copy(uuid.UUID(text).bytes_le)


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


_MONITOR_ENUM_PROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL,
    wintypes.HANDLE,
    wintypes.HDC,
    ctypes.POINTER(wintypes.RECT),
    wintypes.LPARAM,
)


def is_window_fullscreen(widget: QWidget | None) -> bool:
    """Whether `widget` is fullscreen (native Qt fullscreen or borderless overscan)."""
    if widget is None:
        return False
    return bool(widget.isFullScreen() or widget.property(BORDERLESS_FULLSCREEN_PROP))


def calc_borderless_fullscreen_rect(
    monitor_rect: tuple[int, int, int, int],
    all_monitors: list[tuple[int, int, int, int]],
) -> tuple[int, int, int, int]:
    """Return `(x, y, width, height)` covering `monitor_rect` plus 1 physical px
    on an outer edge that does not border another monitor.

    Extending by 1 physical pixel off-screen keeps `rcWindow != rcMonitor`,
    which prevents NVIDIA/AMD WGL drivers and Windows 11 DWM Independent Flip /
    MPO from promoting a frameless window into exclusive fullscreen (the main
    cause of black-screen flickering on secondary monitors when hovering
    overlays, tooltips, or clicking on the primary monitor).
    """
    left, top, right, bottom = monitor_rect
    others = [m for m in all_monitors if m != monitor_rect]

    def _overlaps_any(x1: int, y1: int, x2: int, y2: int) -> bool:
        return any(x1 < m[2] and x2 > m[0] and y1 < m[3] and y2 > m[1] for m in others)

    # Prefer bottom (+1 height) so top-left/top-right stay exact; avoid bleeding
    # onto an adjacent monitor when monitors are stacked vertically or side-by-side.
    if not _overlaps_any(left, bottom, right, bottom + 1):
        return left, top, right - left, (bottom - top) + 1
    if not _overlaps_any(left, top - 1, right, top):
        return left, top - 1, right - left, (bottom - top) + 1
    if not _overlaps_any(right, top, right + 1, bottom):
        return left, top, (right - left) + 1, bottom - top
    if not _overlaps_any(left - 1, top, left, bottom):
        return left - 1, top, (right - left) + 1, bottom - top
    return left, top, right - left, (bottom - top) + 1


def _load_kernel32():
    global _kernel32
    if _kernel32 is not None:
        return _kernel32
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.GetCurrentProcess.argtypes = []
    _kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    _kernel32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.SetPriorityClass.restype = wintypes.BOOL
    return _kernel32


def set_process_background_priority(is_background: bool) -> None:
    """Lower Windows process priority to BELOW_NORMAL while unfocused so games
    or foreground apps on another monitor never lose CPU scheduling to 20+
    video decoder threads, then restore NORMAL when focused again."""
    global _process_priority_bg
    if not env.IS_WINDOWS:
        return
    is_background = bool(is_background)
    if _process_priority_bg is is_background:
        return
    try:
        k32 = _load_kernel32()
        cls = _BELOW_NORMAL_PRIORITY_CLASS if is_background else _NORMAL_PRIORITY_CLASS
        if k32.SetPriorityClass(k32.GetCurrentProcess(), cls):
            _process_priority_bg = is_background
    except OSError:
        pass


def _is_windows_11() -> bool:
    return env.IS_WINDOWS_11


def _colorref(color: QColor) -> int:
    return int(color.red()) | (int(color.green()) << 8) | (int(color.blue()) << 16)


def _load_dwmapi():
    global _dwmapi
    if _dwmapi is not None:
        return
    _dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
    _dwmapi.DwmSetWindowAttribute.argtypes = [
        wintypes.HWND,
        ctypes.c_uint,
        ctypes.c_void_p,
        ctypes.c_uint,
    ]
    _dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long


def _dwm_set(hwnd, attribute, value: int) -> None:
    data = ctypes.c_int(value)
    _dwmapi.DwmSetWindowAttribute(
        hwnd, attribute, ctypes.byref(data), ctypes.sizeof(data)
    )


def _palette(widget: QWidget):
    """The one it is drawn with once the theme has changed. A window that
    hasn't its own takes the application's in an event yet to come, while
    apply_theme asks: a dialog's would still be the old theme's."""

    if widget.testAttribute(Qt.WidgetAttribute.WA_SetPalette):
        return widget.palette()
    return QApplication.palette(widget)


def _has_title_bar(widget: QWidget) -> bool:
    return (
        widget.windowType() in _TITLED
        and not widget.windowFlags() & Qt.WindowType.FramelessWindowHint
    )


def _caption_color(widget: QWidget) -> QColor:
    if widget.property(CAPTION_AS_BACKGROUND):
        # the theme's, where a colour picked is kept below it
        if is_title_bar_themed():
            return QApplication.palette(widget).color(widget.backgroundRole())
        return _palette(widget).color(widget.backgroundRole())
    return QColor(current_colors()["caption"])


def _load_user32():
    global _user32
    if _user32 is not None:
        return
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    _user32.SetWindowPos.restype = wintypes.BOOL
    _user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    _user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    _user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    _user32.GetWindow.argtypes = [wintypes.HWND, ctypes.c_uint]
    _user32.GetWindow.restype = wintypes.HWND
    _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetClassNameW.restype = ctypes.c_int
    _user32.GetForegroundWindow.argtypes = []
    _user32.GetForegroundWindow.restype = wintypes.HWND
    _user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.GetAncestor.argtypes = [wintypes.HWND, ctypes.c_uint]
    _user32.GetAncestor.restype = wintypes.HWND
    _user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    _user32.MonitorFromWindow.restype = wintypes.HANDLE
    _user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_MONITORINFO)]
    _user32.GetMonitorInfoW.restype = wintypes.BOOL
    _user32.EnumDisplayMonitors.argtypes = [
        wintypes.HDC,
        ctypes.c_void_p,
        _MONITOR_ENUM_PROC,
        wintypes.LPARAM,
    ]
    _user32.EnumDisplayMonitors.restype = wintypes.BOOL


def _all_monitor_rects() -> list[tuple[int, int, int, int]]:
    rects: list[tuple[int, int, int, int]] = []

    def _cb(_hmon, _hdc, rect_ptr, _lparam):
        if rect_ptr:
            r = rect_ptr.contents
            rects.append((int(r.left), int(r.top), int(r.right), int(r.bottom)))
        return True

    callback = _MONITOR_ENUM_PROC(_cb)
    _user32.EnumDisplayMonitors(None, None, callback, 0)
    return rects


def apply_borderless_fullscreen_geometry(widget: QWidget) -> bool:
    """Place a frameless window across its current monitor with +1px outer overscan.

    Uses native Win32 physical pixel coordinates directly so mixed-DPI secondary
    monitors never suffer Qt logical-pixel rounding gaps, and keeps
    `rcWindow != rcMonitor` so WGL/DWM never triggers exclusive fullscreen flicker.
    """
    if not env.IS_WINDOWS or QGuiApplication.platformName() != "windows":
        return False
    if widget.windowHandle() is None:
        return False

    _load_user32()
    hwnd_val = int(widget.winId())
    hwnd = wintypes.HWND(hwnd_val)

    hmon = _user32.MonitorFromWindow(hwnd, _MONITOR_DEFAULTTONEAREST)
    if not hmon:
        return False

    info = _MONITORINFO()
    info.cbSize = ctypes.sizeof(_MONITORINFO)
    if not _user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
        return False

    mon_rect = (
        int(info.rcMonitor.left),
        int(info.rcMonitor.top),
        int(info.rcMonitor.right),
        int(info.rcMonitor.bottom),
    )
    if mon_rect[2] <= mon_rect[0] or mon_rect[3] <= mon_rect[1]:
        return False

    all_monitors = _all_monitor_rects() or [mon_rect]
    x, y, width, height = calc_borderless_fullscreen_rect(mon_rect, all_monitors)

    # Ensure WS_BORDER is stripped so no 1px frame ever appears or triggers NCCALCSIZE
    style = _user32.GetWindowLongPtrW(hwnd, _GWL_STYLE)
    if isinstance(style, int) and (style & _WS_BORDER):
        _user32.SetWindowLongPtrW(hwnd, _GWL_STYLE, style & ~_WS_BORDER)

    _user32.SetWindowPos(
        hwnd,
        None,
        x,
        y,
        width,
        height,
        _SWP_NOZORDER | _SWP_NOACTIVATE,
    )
    return True


def _get_taskbar_list2():
    global _taskbar_list2
    if _taskbar_list2 is not False:
        return _taskbar_list2

    _taskbar_list2 = None
    try:
        ole32 = ctypes.WinDLL("ole32", use_last_error=True)
        ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        ole32.CoInitializeEx.restype = ctypes.c_long
        ole32.CoCreateInstance.argtypes = [
            ctypes.POINTER(_GUID),
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_GUID),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        ole32.CoCreateInstance.restype = ctypes.c_long
        ole32.CoInitializeEx(None, 2)

        obj = ctypes.c_void_p()
        hr = ole32.CoCreateInstance(
            ctypes.byref(_GUID.of(_CLSID_TASKBAR_LIST)),
            None,
            _CLSCTX_INPROC_SERVER,
            ctypes.byref(_GUID.of(_IID_TASKBAR_LIST2)),
            ctypes.byref(obj),
        )
        if hr >= 0 and obj:
            vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
            hr_init = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(
                vtbl[_VTBL_HRINIT]
            )
            hr_init(obj)
            _taskbar_list2 = obj
    except OSError:
        _taskbar_list2 = None

    return _taskbar_list2


def mark_fullscreen_window(widget: QWidget, is_fullscreen: bool) -> None:
    """Tell Windows Explorer whether `widget` is fullscreen via ITaskbarList2."""
    if not env.IS_WINDOWS or QGuiApplication.platformName() != "windows":
        return
    if widget.windowHandle() is None:
        return

    hwnd_val = int(widget.winId())
    state = (hwnd_val, bool(is_fullscreen))
    if widget.property("_gp_win32_fs_mark") == state:
        return

    obj = _get_taskbar_list2()
    if not obj:
        return

    try:
        vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        mark = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, wintypes.HWND, wintypes.BOOL
        )(vtbl[_VTBL_MARK_FULLSCREEN])
        mark(obj, wintypes.HWND(hwnd_val), bool(is_fullscreen))
        widget.setProperty("_gp_win32_fs_mark", state)
    except OSError:
        pass


def _window_pid(hwnd) -> int:
    pid = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    return int(pid.value)


def should_window_be_topmost(widget: QWidget, stay_on_top: bool) -> bool:
    """Whether `widget` should currently sit in Windows' topmost z-order band.

    When `stay_on_top` is enabled, the window always stays on top. When
    disabled, it still stays above the Windows taskbar while our app is the
    active foreground window (or while fullscreen and focus is on another
    monitor), then drops HWND_TOPMOST immediately when the user switches to
    another app or taskbar on the same monitor.
    """
    if stay_on_top:
        return True
    is_fs = is_window_fullscreen(widget)
    if not env.IS_WINDOWS or QGuiApplication.platformName() != "windows":
        return is_fs
    if widget.windowHandle() is None:
        return is_fs

    _load_user32()
    hwnd_val = int(widget.winId())
    fg = _user32.GetForegroundWindow()
    if not isinstance(fg, int) or not fg:
        return bool(is_fs or widget.isActiveWindow())

    if _window_pid(fg) == os.getpid():
        return True

    root = _user32.GetAncestor(wintypes.HWND(fg), _GA_ROOT)
    if isinstance(root, int) and root == hwnd_val:
        return True

    if is_fs:
        fg_mon = _user32.MonitorFromWindow(wintypes.HWND(fg), _MONITOR_DEFAULTTONEAREST)
        own_mon = _user32.MonitorFromWindow(
            wintypes.HWND(hwnd_val), _MONITOR_DEFAULTTONEAREST
        )
        if fg_mon and own_mon and fg_mon != own_mon:
            return True

    return False


def _is_taskbar_above(hwnd) -> bool:
    """Whether a Windows taskbar on the SAME monitor sits above `hwnd`."""
    own_mon = _user32.MonitorFromWindow(hwnd, _MONITOR_DEFAULTTONEAREST)
    buf = ctypes.create_unicode_buffer(64)
    prev = _user32.GetWindow(hwnd, _GW_HWNDPREV)
    steps = 0
    while prev and isinstance(prev, int) and steps < _MAX_ZORDER_WALK:
        length = _user32.GetClassNameW(wintypes.HWND(prev), buf, len(buf))
        if isinstance(length, int) and length > 0 and buf.value in _TASKBAR_CLASSES:
            tb_mon = _user32.MonitorFromWindow(
                wintypes.HWND(prev), _MONITOR_DEFAULTTONEAREST
            )
            if not own_mon or not tb_mon or tb_mon == own_mon:
                return True
        prev = _user32.GetWindow(wintypes.HWND(prev), _GW_HWNDPREV)
        steps += 1
    return False


def set_window_topmost(widget: QWidget, is_topmost: bool) -> None:
    """Assert HWND_TOPMOST / HWND_NOTOPMOST without recreating the window.

    On multi-monitor Windows setups (especially mixed-DPI secondary screens),
    Windows' secondary taskbar (Shell_SecondaryTrayWnd) sits in the topmost
    z-order band and can rise above a window when dragged across monitors or
    entering fullscreen. Re-asserting HWND_TOPMOST only when needed avoids
    redundant DWM z-order churn that causes fullscreen flickering.
    """
    if not env.IS_WINDOWS or QGuiApplication.platformName() != "windows":
        return
    if widget.windowHandle() is None:
        return

    _load_user32()
    hwnd_val = int(widget.winId())
    hwnd = wintypes.HWND(hwnd_val)

    ex_style = _user32.GetWindowLongPtrW(hwnd, _GWL_EXSTYLE)
    if isinstance(ex_style, int):
        currently_topmost = bool(ex_style & _WS_EX_TOPMOST)
        if is_topmost and currently_topmost and not _is_taskbar_above(hwnd):
            return
        if not is_topmost and not currently_topmost:
            return

    insert_after = _HWND_TOPMOST if is_topmost else _HWND_NOTOPMOST
    _user32.SetWindowPos(
        hwnd,
        insert_after,
        0,
        0,
        0,
        0,
        _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE | _SWP_NOREDRAW,
    )

    if not is_topmost:
        # HWND_NOTOPMOST places the window at the top of the non-topmost band,
        # which would jump ahead of a newly activated non-topmost foreground
        # app; tuck directly behind that foreground window instead.
        fg = _user32.GetForegroundWindow()
        if (
            isinstance(fg, int)
            and fg
            and fg != hwnd_val
            and _window_pid(fg) != os.getpid()
        ):
            fg_ex = _user32.GetWindowLongPtrW(wintypes.HWND(fg), _GWL_EXSTYLE)
            if isinstance(fg_ex, int) and not (fg_ex & _WS_EX_TOPMOST):
                _user32.SetWindowPos(
                    hwnd,
                    wintypes.HWND(fg),
                    0,
                    0,
                    0,
                    0,
                    _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE | _SWP_NOREDRAW,
                )


def apply_fullscreen_stability(widget: QWidget) -> None:
    """Prevent Windows DWM / GPU exclusive-fullscreen promotion on frameless windows.

    A frameless (WS_POPUP) window covering a monitor's exact bounds without
    WS_BORDER can trigger NVIDIA/AMD OpenGL or DWM DirectFlip exclusive
    fullscreen promotion; overlays, tooltips, or secondary-monitor transitions
    then drop it out and back in, causing black-screen flickering. Adding
    WS_BORDER only while fullscreen (Qt's HasBorderInFullScreen mechanism)
    keeps a 0px client inset while keeping presentation cleanly composited.
    """
    if not env.IS_WINDOWS or QGuiApplication.platformName() != "windows":
        return
    if widget.windowHandle() is None:
        return
    if not (widget.windowFlags() & Qt.WindowType.FramelessWindowHint):
        return

    _load_user32()
    hwnd = wintypes.HWND(int(widget.winId()))
    style = _user32.GetWindowLongPtrW(hwnd, _GWL_STYLE)
    if not isinstance(style, int):
        return

    want_border = widget.isFullScreen()
    has_border = bool(style & _WS_BORDER)
    if has_border == want_border:
        return

    new_style = (style | _WS_BORDER) if want_border else (style & ~_WS_BORDER)
    _user32.SetWindowLongPtrW(hwnd, _GWL_STYLE, new_style)
    _user32.SetWindowPos(
        hwnd,
        None,
        0,
        0,
        0,
        0,
        _SWP_NOMOVE
        | _SWP_NOSIZE
        | _SWP_NOZORDER
        | _SWP_NOACTIVATE
        | _SWP_NOREDRAW
        | _SWP_FRAMECHANGED,
    )


def apply_frameless_corners(widget: QWidget) -> None:
    """Give a frameless window Windows 11 native rounded corners and border."""
    if QGuiApplication.platformName() != "windows":
        return
    if widget.windowHandle() is None:
        return
    if not (widget.windowFlags() & Qt.WindowType.FramelessWindowHint):
        return

    if not _is_windows_11():
        return

    hwnd_val = int(widget.winId())
    flat = is_window_fullscreen(widget) or widget.isMaximized()
    border_color = (
        _DWMWA_COLOR_NONE if flat else _colorref(QColor(current_colors()["border"]))
    )
    state = (hwnd_val, flat, border_color)
    if widget.property("_gp_win32_corners_state") == state:
        return

    _load_dwmapi()
    hwnd = wintypes.HWND(hwnd_val)
    _dwm_set(
        hwnd,
        _DWMWA_WINDOW_CORNER_PREFERENCE,
        _DWMWCP_DONOTROUND if flat else _DWMWCP_ROUND,
    )
    _dwm_set(hwnd, _DWMWA_BORDER_COLOR, border_color)
    widget.setProperty("_gp_win32_corners_state", state)


def apply_native_background(widget: QWidget, *, create: bool = True) -> None:
    if not _is_windows_11() or not _has_title_bar(widget):
        return
    if not create and widget.windowHandle() is None:
        return

    _load_dwmapi()
    hwnd = wintypes.HWND(int(widget.winId()))
    _dwm_set(hwnd, _DWMWA_SYSTEMBACKDROP_TYPE, _DWMSBT_NONE)
    caption = _caption_color(widget)
    _dwm_set(hwnd, _DWMWA_CAPTION_COLOR, _colorref(caption))
    _dwm_set(hwnd, _DWMWA_BORDER_COLOR, _colorref(QColor(current_colors()["border"])))

    if widget.property(CAPTION_AS_BACKGROUND):
        # the title, and the buttons by the window being dark or light, as
        # read best on it
        text = text_color_on(caption)
        _dwm_set(hwnd, _DWMWA_TEXT_COLOR, _colorref(text))
        _dwm_set(hwnd, _DWMWA_USE_IMMERSIVE_DARK_MODE, int(text == WHITE))


class _TitleBars(QObject):
    """Each window coloured as it is shown, before it is on the screen."""

    def eventFilter(self, watched, event) -> bool:
        if (
            event.type() == QEvent.Type.Show
            and isinstance(watched, QWidget)
            and watched.isWindow()
        ):
            apply_native_background(watched)
        return False


def color_title_bars(app) -> None:
    """Every window's title bar in the theme's colours, on Windows 11; again
    as the theme changes (theme._apply_native_window_chrome)."""

    if QGuiApplication.platformName() != "windows" or not _is_windows_11():
        return

    app._title_bars = _TitleBars(app)
    app.installEventFilter(app._title_bars)
