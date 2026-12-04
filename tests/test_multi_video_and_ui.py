"""Tests for playlist window placement memory, dynamic download button scaling,
and 20+ video gaming-friendly pacing / dynamic quality upgrade."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QRect
from PyQt6.QtWidgets import QApplication, QWidget

from gridplayer.mpv_player.player import _decoder_threads_for_count
from gridplayer.mpv_player.quality import is_enlarged_cell, is_high
from gridplayer.mpv_player.renderer import (
    _PACING_BG_PRESENT_INTERVAL_MS,
    _PACING_WALL_BG_INTERVAL_S,
    _PACING_WALL_FOCUSED_INTERVAL_S,
    MpvRenderService,
    VideoRenderer,
)
from gridplayer.params.static import MpvPictureQuality, WindowState
from gridplayer.player.managers.window_state import WindowStateManager
from gridplayer.widgets.video_overlay import OverlayBlock


@pytest.fixture(scope="module", autouse=True)
def _qapp():
    return QApplication.instance() or QApplication([])


def test_playlist_window_state_remembers_screen_position_and_size(mocker):
    window = QWidget()
    window.setGeometry(QRect(120, 90, 1100, 720))
    window.show()

    ctx = SimpleNamespace(
        is_maximized_pre_fullscreen=False,
        is_tray_shown=False,
        is_video_decoding_stopped=False,
        video_blocks=SimpleNamespace(unpaused=[]),
        commands=Mock(),
    )
    mgr = WindowStateManager(parent=window, context=ctx)

    try:
        saved = mgr.window_state()
        assert saved.is_fullscreen is False
        assert saved.is_maximized is False
        payload = json.loads(saved.geometry)
        assert payload["x"] == 120
        assert payload["y"] == 90
        assert payload["w"] == 1100
        assert payload["h"] == 720

        # Closing a playlist must keep current window dimensions instead of shrinking
        mgr.restore_initial_size()
        assert window.width() == 1100
        assert window.height() == 720

        # Move/resize elsewhere, then restore the playlist's saved state
        window.setGeometry(QRect(50, 50, 640, 480))
        mocker.patch.object(mgr, "_rect_on_any_screen", return_value=True)
        mgr.restore_window_state(saved)
        assert window.geometry() == QRect(120, 90, 1100, 720)

        # Fullscreen without pre-maximized flag must enter fullscreen properly
        enter_fs = mocker.patch.object(mgr, "_enter_fullscreen")
        fs_state = WindowState(
            is_maximized=False,
            is_fullscreen=True,
            geometry=saved.geometry,
        )
        mgr.restore_window_state(fs_state)
        enter_fs.assert_called_once()
    finally:
        window.close()


def test_download_button_scales_dynamically_with_grid_cell_size():
    overlay = OverlayBlock()
    overlay.show()
    overlay.set_position(1000, 100_000)
    overlay.set_download_state("idle")

    try:
        # Large cell -> max 3x size (72px)
        overlay.resize(640, 360)
        overlay.lay_out_now()
        large_side = overlay.download_button.width()
        assert large_side == overlay.volume_button.width() * 3

        # Medium cell -> scaled proportionally smaller
        overlay.resize(260, 180)
        overlay.lay_out_now()
        medium_side = overlay.download_button.width()
        assert overlay.volume_button.width() < medium_side < large_side

        # Tiny cell (e.g. 20+ grid) -> shrinks down to 1x base button size
        overlay.resize(150, 100)
        overlay.lay_out_now()
        tiny_side = overlay.download_button.width()
        assert tiny_side == overlay.volume_button.width()
    finally:
        overlay.close()


def test_quality_stays_fast_on_small_cells_and_upgrades_when_enlarged():
    # Small cell in a 20-video grid stays FAST
    assert not is_enlarged_cell(480 * 270)
    assert (
        is_high(MpvPictureQuality.AUTO, 480 * 270, 1920 * 1080, video_count=20) is False
    )

    # Enlarged cell in a 20-video grid dynamically upgrades to HIGH sharpness
    assert is_enlarged_cell(1280 * 720)
    assert (
        is_high(MpvPictureQuality.AUTO, 1280 * 720, 1920 * 1080, video_count=20) is True
    )


def test_decoder_threads_scale_down_for_dense_grids():
    assert _decoder_threads_for_count(4) == 4
    assert _decoder_threads_for_count(10) == 2
    assert _decoder_threads_for_count(20) == 1


def test_renderer_paces_dense_small_cells_but_keeps_enlarged_uncapped():
    renderer = VideoRenderer.__new__(VideoRenderer)
    renderer._videos = [SimpleNamespace() for _ in range(20)]
    renderer.is_app_focused = True

    small_video = SimpleNamespace(player=SimpleNamespace(is_enlarged=False))
    enlarged_video = SimpleNamespace(player=SimpleNamespace(is_enlarged=True))

    assert renderer._cell_min_interval_s(enlarged_video) == 0.0
    assert renderer._cell_min_interval_s(small_video) == pytest.approx(
        _PACING_WALL_FOCUSED_INTERVAL_S
    )

    # Background / gaming on another monitor paces even lighter
    renderer.is_app_focused = False
    assert renderer._cell_min_interval_s(enlarged_video) == 0.0
    assert renderer._cell_min_interval_s(small_video) == pytest.approx(
        _PACING_WALL_BG_INTERVAL_S
    )


def test_render_service_caps_present_cadence_in_background_for_large_grids(mocker):
    service = MpvRenderService.__new__(MpvRenderService)
    service._listeners = {object(): object() for _ in range(16)}
    service._is_app_focused = True
    mocker.patch.object(service, "_active_screen", return_value=None)
    mocker.patch(
        "gridplayer.mpv_player.renderer.paint_interval_s", return_value=1.0 / 144.0
    )

    # Focused -> full 144 Hz refresh cadence
    assert service._frame_interval_ms() < 10.0

    # Unfocused (gaming on primary monitor) -> capped to 30 Hz
    service._is_app_focused = False
    assert service._frame_interval_ms() == pytest.approx(_PACING_BG_PRESENT_INTERVAL_MS)


def test_process_background_priority_toggles_cleanly(mocker):
    from gridplayer.utils import win32_window

    fake_k32 = Mock()
    fake_k32.GetCurrentProcess.return_value = 123
    fake_k32.SetPriorityClass.return_value = 1
    mocker.patch.object(win32_window.env, "IS_WINDOWS", True)
    mocker.patch.object(win32_window, "_process_priority_bg", None)
    mocker.patch.object(win32_window, "_load_kernel32", return_value=fake_k32)

    win32_window.set_process_background_priority(True)
    win32_window.set_process_background_priority(True)  # cached no-op
    win32_window.set_process_background_priority(False)

    assert fake_k32.SetPriorityClass.call_count == 2
    assert (
        fake_k32.SetPriorityClass.call_args_list[0].args[1]
        == win32_window._BELOW_NORMAL_PRIORITY_CLASS
    )
    assert (
        fake_k32.SetPriorityClass.call_args_list[1].args[1]
        == win32_window._NORMAL_PRIORITY_CLASS
    )
