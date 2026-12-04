import base64
import contextlib
import json

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QObject, QRect, QSize, Qt, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import QApplication

from gridplayer.params import env
from gridplayer.params.static import PLAYER_INITIAL_SIZE, PLAYER_MIN_SIZE, WindowState
from gridplayer.player.managers.base import ManagerBase
from gridplayer.playlist_settings import PlaylistSettings
from gridplayer.settings import Settings
from gridplayer.utils.misc import force_terminate
from gridplayer.utils.taskbar import (
    is_taskbar_hiding_available,
    set_hidden_from_taskbar,
)
from gridplayer.widgets.video_overlay import OverlayBlock


class _QuitWatcher(QObject):
    """Sees the application asked to quit, as macOS asks it on Cmd+Q, before
    the windows are asked to close."""

    def __init__(self, on_quit, **kwargs):
        super().__init__(**kwargs)

        self._on_quit = on_quit

    def eventFilter(self, event_object, event):
        if event.type() == QEvent.Type.Quit:
            self._on_quit()

        return False


class WindowStateManager(ManagerBase):
    pause_on_minimize = pyqtSignal()
    closing = pyqtSignal()
    # minimized or in the tray, with nothing on screen to watch
    away_changed = pyqtSignal(bool)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        self._ctx.is_maximized_pre_fullscreen = False
        self._ctx.window_state = self.window_state
        self._ctx.is_pause_minimized = Settings().get("playlist/pause_minimized")

        self.pre_minimize_unpaused = []

        self._is_away = False

        self._is_in_tray = False
        # maximized or full screen, to come back from the tray as it went
        self._tray_restore_state = Qt.WindowState.WindowNoState
        # the other windows that were open, gone to the tray with the player
        self._tray_hidden_windows = []

        # asked to quit rather than to close, which the tray may take
        self._is_quitting = False

        self._stay_on_top = not env.IS_LINUX and bool(
            Settings().get("player/stay_on_top")
        )
        self._is_frameless = bool(Settings().get("player/frameless_window"))
        self._is_borderless_fullscreen = False
        self._pre_fullscreen_geometry: QRect | None = None
        self._last_was_maximized = False
        self._screen_watcher_connected = False

        self._topmost_timer = QTimer(self)
        self._topmost_timer.setSingleShot(True)
        self._topmost_timer.setInterval(60)
        self._topmost_timer.timeout.connect(self._apply_win32_topmost)

        self._save_geometry_timer = QTimer(self)
        self._save_geometry_timer.setSingleShot(True)
        self._save_geometry_timer.setInterval(400)
        self._save_geometry_timer.timeout.connect(self.save_last_window_geometry)

        self._quit_watcher = None

    def init(self):
        self.parent().setMinimumSize(QSize(*PLAYER_MIN_SIZE))
        self.parent().resize(QSize(*PLAYER_INITIAL_SIZE))

        if self._is_frameless:
            self.parent().setWindowFlag(Qt.WindowType.FramelessWindowHint)

        # Linux has window manager for this, the flag doesn't work there anyway
        if self._stay_on_top:
            self.parent().setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)

        self._last_was_maximized = self.restore_last_window_geometry()

        self._ctx.is_maximized_pre_fullscreen = all(
            (
                Settings().get("player/start_fullscreen"),
                Settings().get("player/start_maximized"),
            )
        )

        app = QApplication.instance()

        # In the tray the player is hidden, and closing any other window
        # would quit with it as the last one. Closing the player quits by
        # itself, see closeEvent.
        app.setQuitOnLastWindowClosed(False)

        # logging off closes every window, which must not go to the tray
        app.commitDataRequest.connect(self._set_quitting)

        if env.IS_MACOS:
            # Cmd+Q and Quit in the Dock
            self._quit_watcher = _QuitWatcher(self._set_quitting, parent=self)
            app.installEventFilter(self._quit_watcher)

        if env.IS_MACOS or env.IS_WINDOWS:
            # the Dock icon clicked, or the app opened again / focus changes on Windows
            app.applicationStateChanged.connect(self._on_application_state)

    @property
    def event_map(self):
        return {
            QEvent.Type.WindowStateChange: self.changeEvent,
            QEvent.Type.WindowActivate: self._on_window_activate,
            QEvent.Type.WindowDeactivate: self._on_window_deactivate,
            QEvent.Type.Move: self._on_geometry_changed,
            QEvent.Type.Resize: self._on_geometry_changed,
            QEvent.Type.Close: self.closeEvent,
            QEvent.Type.Show: self.showEvent,
        }

    @property
    def commands(self):
        return {
            "minimize": self.parent().showMinimized,
            "close": self.parent().close,
            "quit": self.cmd_quit,
            "fullscreen": self.cmd_fullscreen,
            "is_fullscreen": self.is_fullscreen,
            "stay_on_top": self.toggle_stay_on_top,
            "is_stay_on_top": self.is_stay_on_top,
            "is_stay_on_top_available": self.is_stay_on_top_available,
            "frameless_window": self.toggle_frameless_window,
            "is_frameless_window": self.is_frameless_window,
            "was_last_maximized": lambda: self._last_was_maximized,
            "activate_window": self.activate_window,
            "toggle_window": self.toggle_window,
            "is_window_away": self.is_window_away,
            "is_pause_minimized": lambda: self._ctx.is_pause_minimized,
            "set_pause_minimized": self.set_pause_minimized,
            "toggle_pause_minimized": self.toggle_pause_minimized,
            "forget_minimize_pause": self.forget_minimize_pause,
        }

    def changeEvent(self, event):
        window = self.parent()

        if (
            window.isMinimized()
            and not self._is_in_tray
            and self._is_minimize_to_tray()
        ):
            # hidden while the minimize is still going on, Windows leaves
            # the window in two minds about its state
            old_state = event.oldState()
            QTimer.singleShot(0, lambda: self._minimize_to_tray(old_state))

        self._update_away()
        self._apply_win32_corners()
        self._schedule_win32_topmost()
        self._schedule_save_geometry()

    def showEvent(self, event):
        if event.spontaneous():
            self._apply_win32_corners()
            self._schedule_win32_topmost()
            return

        self.apply_taskbar(is_showing=True)
        self._connect_screen_watcher()
        self._apply_win32_corners()
        self._apply_win32_topmost()
        self._schedule_win32_topmost()

    def is_fullscreen(self) -> bool:
        return bool(self._is_borderless_fullscreen or self.parent().isFullScreen())

    def is_frameless_window(self) -> bool:
        return self._is_frameless

    def toggle_frameless_window(self):
        value = not self._is_frameless
        Settings().set("player/frameless_window", value)
        self.set_frameless_window(value)

    def set_frameless_window(self, is_frameless: bool):
        is_frameless = bool(is_frameless)
        if is_frameless == self._is_frameless:
            return

        self._is_frameless = is_frameless
        window = self.parent()
        was_visible = window.isVisible()
        was_fullscreen = self.is_fullscreen()
        was_maximized = window.isMaximized()
        saved_rect = (
            self._pre_fullscreen_geometry
            if self._is_borderless_fullscreen
            and self._pre_fullscreen_geometry is not None
            else (window.normalGeometry() if was_maximized else window.geometry())
        )

        if self._is_borderless_fullscreen:
            self._set_borderless_fullscreen_flag(False)

        if env.IS_WINDOWS:
            window.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, self._stay_on_top)
        window.setWindowFlag(Qt.WindowType.FramelessWindowHint, is_frameless)
        if was_visible:
            if was_fullscreen:
                if saved_rect is not None:
                    window.setGeometry(saved_rect)
                window.show()
                self._enter_fullscreen()
            elif was_maximized:
                window.showMaximized()
            else:
                window.setGeometry(saved_rect)
                window.show()
            self._apply_win32_corners()
            self._apply_win32_topmost()

    def _on_geometry_changed(self, _event=None):
        self._schedule_win32_topmost()
        self._schedule_save_geometry()

    def _schedule_save_geometry(self):
        window = self.parent()
        if (
            window is None
            or not window.isVisible()
            or window.isMinimized()
            or self.is_fullscreen()
            or self._is_in_tray
        ):
            return
        self._save_geometry_timer.start()

    def save_last_window_geometry(self):
        window = self.parent()
        if (
            window is None
            or not window.isVisible()
            or window.isMinimized()
            or self.is_fullscreen()
            or self._is_in_tray
        ):
            return

        is_maximized = window.isMaximized()
        rect = window.normalGeometry() if is_maximized else window.geometry()
        if rect.width() < PLAYER_MIN_SIZE[0] or rect.height() < PLAYER_MIN_SIZE[1]:
            return

        payload = {
            "b64": base64.b64encode(bytes(window.saveGeometry())).decode("ascii"),
            "x": rect.x(),
            "y": rect.y(),
            "w": rect.width(),
            "h": rect.height(),
            "maximized": is_maximized,
        }
        with contextlib.suppress(Exception):
            Settings().set(
                "player/last_window_geometry",
                json.dumps(payload, separators=(",", ":")),
            )

    def restore_last_window_geometry(self) -> bool:
        raw = Settings().get("player/last_window_geometry")
        if not raw or not isinstance(raw, str):
            return False

        try:
            data = json.loads(raw)
        except ValueError:
            return False

        if not isinstance(data, dict):
            return False

        x = data.get("x")
        y = data.get("y")
        w = data.get("w")
        h = data.get("h")
        if not all(isinstance(v, int) for v in (x, y, w, h)):
            return False

        w = max(w, PLAYER_MIN_SIZE[0])
        h = max(h, PLAYER_MIN_SIZE[1])
        target = QRect(x, y, w, h)
        if not self._rect_on_any_screen(target):
            return False

        window = self.parent()
        window.setGeometry(target)

        return bool(data.get("maximized", False))

    @staticmethod
    def _rect_on_any_screen(rect: QRect) -> bool:
        screens = QGuiApplication.screens()
        if not screens:
            return True
        for screen in screens:
            overlap = screen.availableGeometry().intersected(rect)
            if overlap.width() >= 40 and overlap.height() >= 40:
                return True
        return False

    def _apply_win32_corners(self):
        if not env.IS_WINDOWS:
            return
        window = self.parent()
        if window is None or not window.isVisible():
            return
        from gridplayer.utils.win32_window import apply_frameless_corners

        apply_frameless_corners(window)

    def is_stay_on_top_available(self) -> bool:
        return not env.IS_LINUX

    def is_stay_on_top(self) -> bool:
        return self._stay_on_top

    def toggle_stay_on_top(self):
        if env.IS_LINUX:
            return
        value = not self._stay_on_top
        Settings().set("player/stay_on_top", value)
        self.set_stay_on_top(value)

    def set_stay_on_top(self, is_on_top: bool):
        if env.IS_LINUX:
            return
        self._stay_on_top = bool(is_on_top)
        if env.IS_WINDOWS:
            self._apply_win32_topmost()
            return

        window = self.parent()
        was_visible = window.isVisible()
        window.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, self._stay_on_top)
        if was_visible:
            window.show()

    def _connect_screen_watcher(self):
        if not env.IS_WINDOWS or self._screen_watcher_connected:
            return
        handle = self.parent().windowHandle()
        if handle is None:
            return
        handle.screenChanged.connect(self._on_screen_changed)
        self._screen_watcher_connected = True

    def _on_screen_changed(self, _screen=None):
        if self._is_borderless_fullscreen and env.IS_WINDOWS:
            from gridplayer.utils.win32_window import (
                apply_borderless_fullscreen_geometry,
            )

            apply_borderless_fullscreen_geometry(self.parent())
        self._apply_win32_corners()
        self._schedule_win32_topmost()

    def _on_window_activate(self, _event=None):
        self._schedule_win32_topmost(delay_ms=0)

    def _on_window_deactivate(self, _event=None):
        self._schedule_win32_topmost(delay_ms=0)

    def _schedule_win32_topmost(self, _event=None, *, delay_ms: int = 60):
        if not env.IS_WINDOWS:
            return
        window = self.parent()
        if window is None or not window.isVisible():
            return
        self._topmost_timer.start(delay_ms)

    def _apply_win32_topmost(self):
        if not env.IS_WINDOWS:
            return
        window = self.parent()
        if window is None or not window.isVisible() or window.isMinimized():
            return
        from gridplayer.utils.win32_window import (
            set_window_topmost,
            should_window_be_topmost,
        )

        set_window_topmost(window, should_window_be_topmost(window, self._stay_on_top))

    def closeEvent(self, event):
        if not self._is_quitting and self._is_close_to_tray() and self.hide_to_tray():
            event.ignore()
            self._ctx.commands.show_tray_note()
            return True

        # Ask about unsaved changes while the window is still up, then take it
        # off screen before closing the playlist: closing it releases the video
        # players, and a hardware video output takes a moment to let go, which
        # the user would otherwise sit and watch happen pane by pane. From the
        # tray, the question brings the window back with it.
        if not self._ctx.commands.check_playlist_save():
            self._is_quitting = False
            event.ignore()
            return True

        # after the question, which can save the playlist somewhere new
        self._ctx.commands.remember_last_playlist()
        self.save_last_window_geometry()

        self.parent().hide()

        self._ctx.commands.force_close_playlist()

        self.closing.emit()

        force_terminate()

    def cmd_quit(self):
        self._is_quitting = True

        self.parent().close()

    def _set_quitting(self, *_):
        self._is_quitting = True

    def _set_borderless_fullscreen_flag(self, is_fullscreen: bool) -> None:
        from gridplayer.utils.win32_window import BORDERLESS_FULLSCREEN_PROP

        self._is_borderless_fullscreen = bool(is_fullscreen)
        self.parent().setProperty(
            BORDERLESS_FULLSCREEN_PROP, self._is_borderless_fullscreen
        )

    def _enter_fullscreen(self):
        window = self.parent()
        was_maximized = window.windowState() == Qt.WindowState.WindowMaximized
        self._ctx.is_maximized_pre_fullscreen = was_maximized

        if (
            env.IS_WINDOWS
            and self._is_frameless
            and QGuiApplication.platformName() == "windows"
        ):
            from gridplayer.utils.win32_window import (
                apply_borderless_fullscreen_geometry,
            )

            self._pre_fullscreen_geometry = (
                window.normalGeometry() if was_maximized else window.geometry()
            )
            if was_maximized:
                window.showNormal()
            self._set_borderless_fullscreen_flag(True)
            if not apply_borderless_fullscreen_geometry(window):
                self._set_borderless_fullscreen_flag(False)
                window.showFullScreen()
        else:
            window.showFullScreen()

        self._apply_win32_corners()
        self._apply_win32_topmost()
        self._schedule_win32_topmost()

    def _exit_fullscreen(self):
        window = self.parent()
        if self._is_borderless_fullscreen:
            self._set_borderless_fullscreen_flag(False)
            if self._ctx.is_maximized_pre_fullscreen:
                window.showMaximized()
            else:
                if self._pre_fullscreen_geometry is not None:
                    window.setGeometry(self._pre_fullscreen_geometry)
                if window.isMaximized() or window.isFullScreen():
                    window.showNormal()
            self._pre_fullscreen_geometry = None
        elif self._ctx.is_maximized_pre_fullscreen:
            window.showMaximized()
        else:
            window.showNormal()

        self._ctx.is_maximized_pre_fullscreen = False
        self._apply_win32_corners()
        self._apply_win32_topmost()
        self._schedule_win32_topmost()

    def cmd_fullscreen(self):
        if self.is_fullscreen():
            self._exit_fullscreen()
        else:
            self._enter_fullscreen()

    def set_pause_minimized(self, is_pause):
        self._ctx.is_pause_minimized = is_pause

    def forget_minimize_pause(self):
        """Played or paused while minimized, by the media keys: the videos
        are left as they are on return, rather than played again."""

        self.pre_minimize_unpaused = []

    def toggle_pause_minimized(self):
        value = not self._ctx.is_pause_minimized
        PlaylistSettings().set("playlist/pause_minimized", value)
        self.set_pause_minimized(value)

    def restore_initial_size(self):
        if not self.parent().isMaximized() and not self.is_fullscreen():
            self.parent().resize(QSize(*PLAYER_INITIAL_SIZE))

    def activate_window(self):
        window = self.parent()

        if self._is_in_tray:
            self._show_from_tray()
        elif window.isMinimized():
            window.setWindowState(
                window.windowState() & ~Qt.WindowState.WindowMinimized
            )

        window.raise_()
        window.activateWindow()
        self._apply_win32_topmost()

    def toggle_window(self):
        """The tray icon clicked: the window back, or off to the tray."""

        if self.is_window_away():
            self.activate_window()
        else:
            self.hide_to_tray()

    def is_window_away(self) -> bool:
        return self._is_in_tray or self.parent().isMinimized()

    def hide_to_tray(self, restore_state=None) -> bool:
        """Take the player off screen, to the tray icon. Whether it went.

        Not while a dialog waits for an answer: it would be left on screen
        with nothing to come back to.
        """

        if self._is_in_tray:
            return True

        if not self._ctx.is_tray_shown or QApplication.activeModalWidget():
            return False

        window = self.parent()

        if restore_state is None:
            restore_state = window.windowState()

        self._tray_restore_state = restore_state & ~Qt.WindowState.WindowMinimized
        self.save_last_window_geometry()

        self._is_in_tray = True

        self._hide_other_windows()
        window.hide()

        self._update_away()

        if Settings().get("player/tray_stop_video"):
            self._ctx.commands.set_video_decoding_stopped(True)

        return True

    def _minimize_to_tray(self, old_state):
        if not self.parent().isMinimized() or self._is_in_tray:
            return

        self.hide_to_tray(old_state)

    def _show_from_tray(self):
        self._is_in_tray = False

        window = self.parent()

        window.setWindowState(self._tray_restore_state)
        window.show()
        if self._is_borderless_fullscreen and env.IS_WINDOWS:
            from gridplayer.utils.win32_window import (
                apply_borderless_fullscreen_geometry,
            )

            apply_borderless_fullscreen_geometry(window)
            self._apply_win32_corners()
            self._apply_win32_topmost()

        self._show_other_windows()

        self._update_away()

        # the pictures back on a window that is up to show them
        if self._ctx.is_video_decoding_stopped:
            self._ctx.commands.set_video_decoding_stopped(False)

    def _hide_other_windows(self):
        player = self.parent()

        self._tray_hidden_windows = [
            w
            for w in QApplication.topLevelWidgets()
            if w is not player
            and w.isVisible()
            and w.windowType() in {Qt.WindowType.Window, Qt.WindowType.Dialog}
            and not isinstance(w, OverlayBlock)
        ]

        for w in self._tray_hidden_windows:
            w.hide()

    def _show_other_windows(self):
        for w in self._tray_hidden_windows:
            if not sip.isdeleted(w):
                w.show()

        self._tray_hidden_windows = []

    def _update_away(self):
        is_away = self.is_window_away()

        if is_away == self._is_away:
            return

        self._is_away = is_away

        if self._ctx.is_pause_minimized:
            if is_away:
                self.pre_minimize_unpaused = self._ctx.video_blocks.unpaused
                self.pause_on_minimize.emit()
            else:
                for v in self.pre_minimize_unpaused:
                    v.set_pause(False)
                self.pre_minimize_unpaused = []

        self.away_changed.emit(is_away)

    def _on_application_state(self, state):
        if (
            env.IS_MACOS
            and state == Qt.ApplicationState.ApplicationActive
            and self._is_in_tray
        ):
            self.activate_window()
        elif env.IS_WINDOWS:
            delay = 0 if state == Qt.ApplicationState.ApplicationInactive else 20
            self._schedule_win32_topmost(delay_ms=delay)

    def _is_minimize_to_tray(self) -> bool:
        if not Settings().get("player/tray_icon"):
            return False

        # with no button in the taskbar, a window minimized has nowhere else
        return Settings().get("player/minimize_to_tray") or self._is_taskbar_hidden()

    def _is_close_to_tray(self) -> bool:
        return Settings().get("player/tray_icon") and Settings().get(
            "player/close_to_tray"
        )

    def _is_taskbar_hidden(self) -> bool:
        return (
            Settings().get("player/tray_icon")
            and Settings().get("player/hide_taskbar")
            and is_taskbar_hiding_available()
            and self._ctx.is_tray_shown
        )

    def apply_taskbar(self, *_, is_showing=False):
        set_hidden_from_taskbar(
            self.parent(), self._is_taskbar_hidden(), is_showing=is_showing
        )

    def window_state(self):
        is_maximized = (
            self.parent().isMaximized() or self._ctx.is_maximized_pre_fullscreen
        )

        if self._is_in_tray:
            is_maximized = is_maximized or bool(
                self._tray_restore_state & Qt.WindowState.WindowMaximized
            )
            is_fullscreen = self._is_borderless_fullscreen or bool(
                self._tray_restore_state & Qt.WindowState.WindowFullScreen
            )
        else:
            is_fullscreen = self.is_fullscreen()

        return WindowState(
            is_maximized=is_maximized,
            is_fullscreen=is_fullscreen,
            geometry=base64.b64encode(bytes(self.parent().saveGeometry())).decode(),
        )

    @pyqtSlot(WindowState)
    def restore_window_state(self, window_state):
        geometry = base64.b64decode(window_state.geometry.encode())

        self.parent().restoreGeometry(geometry)

        # in the tray, the window comes back as the playlist has it
        if self._is_in_tray:
            if window_state.is_fullscreen and window_state.is_maximized:
                self._ctx.is_maximized_pre_fullscreen = True
                self._tray_restore_state = Qt.WindowState.WindowFullScreen
            elif window_state.is_maximized and not window_state.is_fullscreen:
                self._tray_restore_state = Qt.WindowState.WindowMaximized
            else:
                self._tray_restore_state = Qt.WindowState.WindowNoState
            return

        if window_state.is_fullscreen:
            if window_state.is_maximized:
                self._ctx.is_maximized_pre_fullscreen = True
                self._enter_fullscreen()

        elif window_state.is_maximized:
            self.parent().showMaximized()
