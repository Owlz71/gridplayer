"""Windows system-wide global hotkeys via Win32 RegisterHotKey / WM_HOTKEY.

Hotkeys are registered to the GUI thread (hwnd = None) so they keep working
even when the player window is minimized, hidden to the tray, or recreated
(e.g. toggling borderless window mode).
"""

from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes

from PyQt6.QtCore import QAbstractNativeEventFilter, QObject, QTimer, pyqtSignal
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import QApplication

from gridplayer.params import env
from gridplayer.utils.keymap import is_global_shortcut, strip_global_prefix

_log = logging.getLogger(__name__)

_WM_HOTKEY = 0x0312
_MSG_MESSAGE_AT = wintypes.MSG.message.offset

_MOD_ALT = 0x0001
_MOD_CONTROL = 0x0002
_MOD_SHIFT = 0x0004
_MOD_WIN = 0x0008

_MODIFIER_MAP = {
    "alt": _MOD_ALT,
    "ctrl": _MOD_CONTROL,
    "control": _MOD_CONTROL,
    "shift": _MOD_SHIFT,
    "meta": _MOD_WIN,
    "win": _MOD_WIN,
}

_NAMED_VK: dict[str, int] = {
    "space": 0x20,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "backtab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "del": 0x2E,
    "delete": 0x2E,
    "ins": 0x2D,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pgup": 0x21,
    "pageup": 0x21,
    "pgdown": 0x22,
    "pagedown": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "pause": 0x13,
    "capslock": 0x14,
    "caps lock": 0x14,
    "print": 0x2C,
    "media play": 0xB3,
    "media pause": 0xB3,
    "toggle media play/pause": 0xB3,
    "media stop": 0xB2,
    "media next": 0xB0,
    "media previous": 0xB1,
    "volume up": 0xAF,
    "volume down": 0xAE,
    "volume mute": 0xAD,
    "+": 0xBB,
    "=": 0xBB,
    "-": 0xBD,
    ",": 0xBC,
    ".": 0xBE,
    "/": 0xBF,
    ";": 0xBA,
    "'": 0xDE,
    "[": 0xDB,
    "]": 0xDD,
    "\\": 0xDC,
    "`": 0xC0,
    "*": 0x6A,
}

_user32 = None


def _load_user32():
    global _user32
    if _user32 is not None:
        return _user32
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.RegisterHotKey.argtypes = [
        wintypes.HWND,
        ctypes.c_int,
        wintypes.UINT,
        wintypes.UINT,
    ]
    user32.RegisterHotKey.restype = wintypes.BOOL
    user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.UnregisterHotKey.restype = wintypes.BOOL
    user32.VkKeyScanW.argtypes = [wintypes.WCHAR]
    user32.VkKeyScanW.restype = ctypes.c_short
    _user32 = user32
    return _user32


def _split_chord(chord: str) -> list[str]:
    """Split a PortableText chord like 'Ctrl+Alt++' into tokens, keeping a
    trailing '+' as the key token."""
    text = chord.strip()
    if not text:
        return []
    if text == "+":
        return ["+"]
    if text.endswith("++"):
        prefix = [p for p in text[:-2].split("+") if p]
        return [*prefix, "+"]
    return [p.strip() for p in text.split("+") if p.strip()]


def _vk_for_key(key_name: str) -> int | None:
    lower = key_name.lower()
    if lower in _NAMED_VK:
        return _NAMED_VK[lower]

    if len(key_name) == 1:
        ch = key_name.upper()
        if "A" <= ch <= "Z" or "0" <= ch <= "9":
            return ord(ch)
        if env.IS_WINDOWS:
            try:
                scan = _load_user32().VkKeyScanW(key_name)
                if scan != -1:
                    return scan & 0xFF
            except OSError:
                return None
        return None

    if lower.startswith("f") and lower[1:].isdigit():
        num = int(lower[1:])
        if 1 <= num <= 24:
            return 0x6F + num

    return None


def parse_win32_hotkey(shortcut: str) -> tuple[int, int] | None:
    """Convert a shortcut (with or without 'Global:' prefix) into `(mods, vk)`.

    Returns None if the key cannot be represented as a Win32 virtual key.
    """
    chord = strip_global_prefix(shortcut).strip()
    if not chord:
        return None

    tokens = _split_chord(chord)
    if not tokens:
        return None

    *mod_tokens, key_token = tokens
    mods = 0
    for token in mod_tokens:
        bit = _MODIFIER_MAP.get(token.lower())
        if bit is None:
            return None
        mods |= bit

    vk = _vk_for_key(key_token)
    if vk is None:
        return None

    return mods, vk


class _HotkeyEventFilter(QAbstractNativeEventFilter):
    def __init__(self, on_hotkey):
        super().__init__()
        self._on_hotkey = on_hotkey

    def nativeEventFilter(self, eventType, message):
        address = int(message)
        if (
            ctypes.c_uint.from_address(address + _MSG_MESSAGE_AT).value == _WM_HOTKEY
            and bytes(eventType) == b"windows_generic_MSG"
        ):
            msg = wintypes.MSG.from_address(address)
            if self._on_hotkey(int(msg.wParam)):
                return True, 0
        return False, 0


class Win32GlobalHotkeys(QObject):
    """Registers and dispatches Windows system-wide hotkeys."""

    triggered = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._id_to_action: dict[int, str] = {}
        self._registered_ids: list[int] = []
        self._next_id = 1
        self._filter: _HotkeyEventFilter | None = None
        self._is_closed = False

    def set_bindings(self, bindings: dict[str, list[str]]) -> list[tuple[str, str]]:
        """Register every `Global:...` shortcut in `bindings`.

        Returns a list of `(action_id, shortcut)` pairs that could not be
        registered (for example, already reserved by Windows or another app).
        """
        self.clear()
        if (
            self._is_closed
            or not env.IS_WINDOWS
            or QGuiApplication.platformName() != "windows"
        ):
            return []

        entries: list[tuple[str, str, int, int]] = []
        failed: list[tuple[str, str]] = []
        for action_id, shortcuts in bindings.items():
            for sc in shortcuts:
                if not is_global_shortcut(sc):
                    continue
                parsed = parse_win32_hotkey(sc)
                if parsed is None:
                    failed.append((action_id, sc))
                    continue
                mods, vk = parsed
                entries.append((action_id, sc, mods, vk))

        if not entries:
            return failed

        user32 = _load_user32()
        for action_id, sc, mods, vk in entries:
            hotkey_id = self._next_id
            self._next_id += 1
            if user32.RegisterHotKey(None, hotkey_id, mods, vk):
                self._id_to_action[hotkey_id] = action_id
                self._registered_ids.append(hotkey_id)
            else:
                failed.append((action_id, sc))
                _log.warning(
                    "Could not register global shortcut %s for %s (error %s)",
                    sc,
                    action_id,
                    ctypes.get_last_error(),
                )

        if self._registered_ids and self._filter is None:
            app = QApplication.instance()
            if app is not None:
                self._filter = _HotkeyEventFilter(self._handle_hotkey)
                app.installNativeEventFilter(self._filter)

        return failed

    def _handle_hotkey(self, hotkey_id: int) -> bool:
        action_id = self._id_to_action.get(hotkey_id)
        if action_id is None:
            return False

        # Never fire while a modal dialog (e.g. Settings / shortcut capture) is open
        if QApplication.activeModalWidget() is not None:
            return False

        # Dispatch asynchronously so Qt slots never run inside nativeEventFilter
        QTimer.singleShot(0, lambda a=action_id: self._emit_triggered(a))
        return True

    def _emit_triggered(self, action_id: str) -> None:
        if not self._is_closed:
            self.triggered.emit(action_id)

    def clear(self) -> None:
        if self._registered_ids and env.IS_WINDOWS:
            user32 = _load_user32()
            for hotkey_id in self._registered_ids:
                user32.UnregisterHotKey(None, hotkey_id)
        self._registered_ids.clear()
        self._id_to_action.clear()

        if self._filter is not None:
            app = QApplication.instance()
            if app is not None:
                app.removeNativeEventFilter(self._filter)
            self._filter = None

    def close(self) -> None:
        self._is_closed = True
        self.clear()
