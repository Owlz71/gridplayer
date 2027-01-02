"""Master volume scaling for all videos without changing individual volumes.

Holding Ctrl+Alt over the player displays a floating global volume bar;
scrolling the mouse wheel (or dragging the bar) adjusts the global volume.
"""

from __future__ import annotations

from PyQt6.QtCore import QEvent, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QGuiApplication, QWindow
from PyQt6.QtWidgets import QApplication, QWidget

from gridplayer.player.managers.base import ManagerBase
from gridplayer.settings import Settings
from gridplayer.utils.keymap import WheelNotches
from gridplayer.utils.qt import is_modal_open
from gridplayer.widgets.global_volume import GlobalVolumeOverlay

GLOBAL_VOLUME_STEP = 0.05

_CTRL_ALT = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
_DISALLOWED_MODS = Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.MetaModifier
_POLL_INTERVAL_MS = 80


def _is_ctrl_alt_held(modifiers: Qt.KeyboardModifier) -> bool:
    return (modifiers & _CTRL_ALT) == _CTRL_ALT and not (modifiers & _DISALLOWED_MODS)


def _modifiers_after_press(event) -> Qt.KeyboardModifier:
    mods = event.modifiers()
    key = event.key()
    if key == Qt.Key.Key_Control:
        mods |= Qt.KeyboardModifier.ControlModifier
    elif key in (Qt.Key.Key_Alt, Qt.Key.Key_AltGr):
        mods |= Qt.KeyboardModifier.AltModifier
    return mods


def _modifiers_after_release(event) -> Qt.KeyboardModifier:
    mods = event.modifiers()
    key = event.key()
    if key == Qt.Key.Key_Control:
        mods &= ~Qt.KeyboardModifier.ControlModifier
    elif key in (Qt.Key.Key_Alt, Qt.Key.Key_AltGr):
        mods &= ~Qt.KeyboardModifier.AltModifier
    return mods


class GlobalVolumeManager(ManagerBase):
    global_volume_changed = pyqtSignal(float)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        saved = Settings().get("player/global_volume")
        self._volume = max(0.0, min(1.0, round(float(saved), 2)))
        self._last_nonzero_volume = self._volume if self._volume > 0.0 else 1.0
        self._ctx.global_volume = self._volume

        self._overlay: GlobalVolumeOverlay | None = None
        self._wheel_notches = WheelNotches()

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(_POLL_INTERVAL_MS)
        self._poll_timer.timeout.connect(self._poll_modifiers)

    @property
    def commands(self):
        return {
            "get_global_volume": self.get_volume,
            "set_global_volume": self.set_volume,
            "global_volume_increase": self.volume_increase,
            "global_volume_decrease": self.volume_decrease,
        }

    @property
    def event_map(self):
        return {
            QEvent.Type.KeyPress: self._on_key_press,
            QEvent.Type.KeyRelease: self._on_key_release,
            QEvent.Type.Wheel: self._on_wheel,
            QEvent.Type.ApplicationDeactivate: self._hide_overlay,
            QEvent.Type.WindowDeactivate: self._on_window_deactivate,
            QEvent.Type.Hide: self._on_hide,
        }

    def eventFilter(self, event_object, event) -> bool:
        if isinstance(event_object, QWindow):
            return False

        return super().eventFilter(event_object, event)

    def get_volume(self) -> float:
        return self._volume

    def set_volume(self, volume: float) -> None:
        clamped = max(0.0, min(1.0, round(float(volume), 2)))
        if clamped > 0.0:
            self._last_nonzero_volume = clamped

        if clamped == self._volume:
            if self._overlay is not None and self._overlay.isVisible():
                self._overlay.set_volume(self._volume)
            return

        self._volume = clamped
        self._ctx.global_volume = self._volume
        Settings().set("player/global_volume", self._volume)

        if self._overlay is not None and self._overlay.isVisible():
            self._overlay.set_volume(self._volume)

        self.global_volume_changed.emit(self._volume)

    def volume_increase(self, steps: int = 1) -> None:
        self.set_volume(self._volume + GLOBAL_VOLUME_STEP * steps)

    def volume_decrease(self, steps: int = 1) -> None:
        self.set_volume(self._volume - GLOBAL_VOLUME_STEP * steps)

    def toggle_mute(self) -> None:
        if self._volume > 0.0:
            self._last_nonzero_volume = self._volume
            self.set_volume(0.0)
        else:
            self.set_volume(self._last_nonzero_volume)

    def cleanup(self) -> None:
        self._hide_overlay()
        if self._overlay is not None:
            self._overlay.deleteLater()
            self._overlay = None

    def _is_own_overlay(self, event_object) -> bool:
        if self._overlay is None or not isinstance(event_object, QWidget):
            return False
        return event_object.window() is self._overlay

    def _can_show_for(self, event_object) -> bool:
        if is_modal_open() or QApplication.activePopupWidget() is not None:
            return False
        if self._is_own_overlay(event_object):
            return True
        if self.is_elsewhere(event_object):
            return False
        return self.parent().isVisible()

    def _show_overlay(self) -> None:
        if self._overlay is None:
            self._overlay = GlobalVolumeOverlay(self.parent())
            self._overlay.volume_changed.connect(self.set_volume)
            self._overlay.mute_toggled.connect(self.toggle_mute)

        self._overlay.show_over_parent(self._volume)
        if not self._poll_timer.isActive():
            self._poll_timer.start()

    def _hide_overlay(self) -> None:
        self._poll_timer.stop()
        if self._overlay is not None:
            self._overlay.hide_overlay()

    def _on_key_press(self, event, event_object) -> bool:
        if _is_ctrl_alt_held(_modifiers_after_press(event)):
            if self._can_show_for(event_object):
                self._show_overlay()
        else:
            self._hide_overlay()
        return False

    def _on_key_release(self, event) -> bool:
        if not _is_ctrl_alt_held(_modifiers_after_release(event)):
            self._hide_overlay()
        return False

    def _on_wheel(self, event, event_object) -> bool:
        if not _is_ctrl_alt_held(event.modifiers()):
            return False

        if not self._can_show_for(event_object):
            return False

        self._show_overlay()

        delta = event.angleDelta()
        turn = delta.y() if delta.y() != 0 else delta.x()
        if turn == 0:
            event.accept()
            return True

        notches = self._wheel_notches.notches(event)
        if notches > 0:
            if turn > 0:
                self.volume_increase(notches)
            else:
                self.volume_decrease(notches)

        event.accept()
        return True

    def _on_window_deactivate(self, event, event_object) -> bool:
        if event_object is self.parent():
            self._hide_overlay()
        return False

    def _on_hide(self, event, event_object) -> bool:
        if event_object is self.parent():
            self._hide_overlay()
        return False

    def _poll_modifiers(self) -> None:
        if (
            not _is_ctrl_alt_held(QGuiApplication.queryKeyboardModifiers())
            or QApplication.activeWindow() is None
            or is_modal_open()
            or not self.parent().isVisible()
        ):
            self._hide_overlay()
