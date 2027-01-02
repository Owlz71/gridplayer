"""Unit tests for global shortcut normalization, Win32 hotkey parsing, and dispatch."""

from __future__ import annotations

from unittest.mock import Mock

import pytest
from PyQt6.QtWidgets import QApplication

from gridplayer.utils import global_hotkeys
from gridplayer.utils.keymap import (
    is_global_shortcut,
    make_global_shortcut,
    normalize_shortcut,
    qkeysequences_for_shortcut,
    strip_global_prefix,
)


@pytest.fixture(scope="module", autouse=True)
def _qapp():
    return QApplication.instance() or QApplication([])


def test_global_shortcut_normalization():
    assert is_global_shortcut("Global:Ctrl+Alt+Space")
    assert is_global_shortcut("global:f9")
    assert not is_global_shortcut("Ctrl+Alt+Space")

    assert strip_global_prefix("Global:Ctrl+Alt+Space") == "Ctrl+Alt+Space"
    assert make_global_shortcut("Ctrl+Alt+Space") == "Global:Ctrl+Alt+Space"
    assert make_global_shortcut("Global:Ctrl+Alt+Space") == "Global:Ctrl+Alt+Space"

    assert normalize_shortcut("global:ctrl+alt+p") == "Global:Ctrl+Alt+P"
    assert normalize_shortcut("Global:Ctrl+Return") == "Global:Ctrl+Enter"
    assert normalize_shortcut("Global:Alt+CapsLock") == "Global:Alt+CapsLock"
    # Mouse chords and hold keys cannot be global hotkeys
    assert normalize_shortcut("Global:Click") is None
    assert normalize_shortcut("Global:Hold Shift") is None
    assert normalize_shortcut("Global:") is None

    # Global shortcuts are not bound to local QActions
    assert qkeysequences_for_shortcut("Global:Ctrl+Alt+Space") == []


@pytest.mark.parametrize(
    ("shortcut", "expected"),
    [
        ("Global:Ctrl+Alt+Space", (0x0002 | 0x0001, 0x20)),
        ("Global:Ctrl+Shift+Right", (0x0002 | 0x0004, 0x27)),
        ("Global:Meta+F9", (0x0008, 0x78)),
        ("Global:Alt+M", (0x0001, ord("M"))),
        ("Global:Alt+CapsLock", (0x0001, 0x14)),
        ("Global:Ctrl+Alt+0", (0x0002 | 0x0001, ord("0"))),
        ("Global:Ctrl+Alt++", (0x0002 | 0x0001, 0xBB)),
        ("Global:Ctrl+Alt+]", (0x0002 | 0x0001, 0xDD)),
        ("F12", (0, 0x7B)),
        ("", None),
        ("Global:NotAMod+A", None),
    ],
)
def test_parse_win32_hotkey(shortcut, expected):
    assert global_hotkeys.parse_win32_hotkey(shortcut) == expected


def test_win32_global_hotkeys_register_dispatch_and_clear(mocker):
    fake_user32 = Mock()
    fake_user32.RegisterHotKey.side_effect = [1, 0]
    mocker.patch.object(global_hotkeys, "_load_user32", return_value=fake_user32)
    mocker.patch.object(global_hotkeys.env, "IS_WINDOWS", True)
    mocker.patch.object(
        global_hotkeys.QGuiApplication, "platformName", return_value="windows"
    )

    backend = global_hotkeys.Win32GlobalHotkeys()
    fired: list[str] = []
    backend.triggered.connect(fired.append)

    failed = backend.set_bindings(
        {
            "Play / Pause [ALL]": ["Space", "Global:Ctrl+Alt+Space"],
            "Fullscreen": ["F", "Global:Ctrl+Alt+F"],
        }
    )

    assert fake_user32.RegisterHotKey.call_count == 2
    assert failed == [("Fullscreen", "Global:Ctrl+Alt+F")]

    # Simulate WM_HOTKEY for the registered hotkey ID (1)
    assert backend._handle_hotkey(1) is True
    QApplication.processEvents()
    assert fired == ["Play / Pause [ALL]"]

    # Ignored when a modal dialog is open
    mocker.patch.object(
        global_hotkeys.QApplication, "activeModalWidget", return_value=object()
    )
    assert backend._handle_hotkey(1) is False

    backend.close()
    fake_user32.UnregisterHotKey.assert_called_once_with(None, 1)


def test_global_hotkeys_manager_suspend_resume_and_trigger(mocker):
    from gridplayer.player.managers.global_hotkeys import GlobalHotkeysManager

    mocker.patch("gridplayer.player.managers.global_hotkeys.env.IS_WINDOWS", True)
    fake_backend = Mock()
    fake_backend.triggered = Mock()
    mocker.patch(
        "gridplayer.player.managers.global_hotkeys.Win32GlobalHotkeys",
        return_value=fake_backend,
    )

    ctx = Mock()
    ctx.actions_manager.bindings = {"Fullscreen": ["F", "Global:Ctrl+Alt+F"]}
    ctx.commands.is_window_away.return_value = True

    mgr = GlobalHotkeysManager(context=ctx)
    mgr.set_enabled(True)
    fake_backend.set_bindings.assert_called_once_with(ctx.actions_manager.bindings)

    mgr.suspend()
    fake_backend.clear.assert_called_once()
    fake_backend.set_bindings.reset_mock()
    mgr.refresh()
    fake_backend.set_bindings.assert_not_called()

    mgr.resume()
    fake_backend.set_bindings.assert_called_once_with(ctx.actions_manager.bindings)

    mgr._on_triggered("Fullscreen")
    ctx.actions_manager.trigger.assert_called_once_with("Fullscreen")
    ctx.commands.forget_minimize_pause.assert_called_once()

    mgr.cleanup()
    fake_backend.close.assert_called_once()
