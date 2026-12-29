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


def test_decoder_threads_scale_by_cpu_cores(mocker):
    mocker.patch("gridplayer.mpv_player.player.os.cpu_count", return_value=20)
    assert _decoder_threads_for_count(4) == 4
    assert _decoder_threads_for_count(10) == 2
    assert _decoder_threads_for_count(20) == 2

    mocker.patch("gridplayer.mpv_player.player.os.cpu_count", return_value=8)
    assert _decoder_threads_for_count(20) == 1


def test_renderer_keeps_cells_uncapped_for_60fps_plus():
    renderer = VideoRenderer.__new__(VideoRenderer)
    renderer._videos = [SimpleNamespace() for _ in range(20)]
    renderer.is_app_focused = True

    small_video = SimpleNamespace(player=SimpleNamespace(is_enlarged=False))
    enlarged_video = SimpleNamespace(player=SimpleNamespace(is_enlarged=True))

    assert renderer._cell_min_interval_s(enlarged_video) == 0.0
    assert renderer._cell_min_interval_s(small_video) == 0.0

    renderer.is_app_focused = False
    assert renderer._cell_min_interval_s(enlarged_video) == 0.0
    assert renderer._cell_min_interval_s(small_video) == 0.0


def test_render_service_caps_background_present_at_60hz_for_large_grids(mocker):
    service = MpvRenderService.__new__(MpvRenderService)
    service._listeners = {object(): object() for _ in range(16)}
    service._is_app_focused = True
    mocker.patch.object(service, "_active_screen", return_value=None)
    mocker.patch(
        "gridplayer.mpv_player.renderer.paint_interval_s", return_value=1.0 / 144.0
    )

    # Focused -> full 144 Hz refresh cadence
    assert service._frame_interval_ms() < 10.0

    # Unfocused (gaming on primary monitor) -> smooth 60 Hz floor (16.67ms)
    service._is_app_focused = False
    assert service._frame_interval_ms() == pytest.approx(_PACING_BG_PRESENT_INTERVAL_MS)
    assert service._frame_interval_ms() < 17.0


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


def test_fast_uses_rgba8_fbo_and_high_restores_auto():
    from gridplayer.mpv_player.quality import FAST, high_options

    assert FAST["fbo-format"] == "rgba8"
    high = high_options(
        lambda name: {"default-value": "auto"} if name == "fbo-format" else None
    )
    assert high["fbo-format"] == "auto"


def test_renderer_coalesces_dense_shared_gl_rounds():
    import collections

    from gridplayer.mpv_player.renderer import _GL_BATCH_INTERVAL_S

    renderer = VideoRenderer.__new__(VideoRenderer)
    renderer.is_gl_output = True
    renderer._is_stopping = False
    renderer._jobs = collections.deque()
    renderer._last_round_at = 10.0

    # Small grid (<6 videos): zero batching delay
    renderer._videos = [SimpleNamespace() for _ in range(4)]
    assert renderer._batch_wait_s(10.001) == 0.0

    # Dense grid (12 videos): coalesces within 1/120s window
    renderer._videos = [SimpleNamespace() for _ in range(12)]
    wait = renderer._batch_wait_s(10.002)
    assert wait == pytest.approx(_GL_BATCH_INTERVAL_S - 0.002)

    # Pending lifecycle job bypasses batch wait immediately
    renderer._jobs.append((lambda v: None, SimpleNamespace()))
    assert renderer._batch_wait_s(10.002) == 0.0


def test_proactive_hwdec_split_on_high_core_cpu(mocker):
    import logging

    from gridplayer.mpv_player.renderer import PROACTIVE_HWDEC_MAX_VIDEOS

    service = MpvRenderService.__new__(MpvRenderService)
    service._log = logging.getLogger("test")
    service._listeners = {}
    service._own_window_players = set()
    service._gpu_decoder_overloaded_until = 0.0

    def _fake_player(*, has_restarted=False, can_spill=True):
        p = SimpleNamespace(
            is_using_hwdec=True,
            has_restarted=has_restarted,
            can_spill_to_cpu=can_spill,
            spilled=False,
        )

        def spill():
            if not p.can_spill_to_cpu:
                return False
            p.spilled = True
            p.is_using_hwdec = False
            p.can_spill_to_cpu = False
            return True

        p.spill_to_cpu = spill
        return p

    # 8 already-playing cells + 4 newly added cells on a 20-core CPU (e.g. 265K)
    playing = [_fake_player(has_restarted=True) for _ in range(8)]
    new_cells = [_fake_player(has_restarted=False) for _ in range(4)]
    all_players = playing + new_cells

    # Low-core CPU (8 cores): no proactive spill
    mocker.patch("gridplayer.mpv_player.renderer.os.cpu_count", return_value=8)
    service._rebalance_hwdec(all_players)
    assert sum(1 for p in all_players if p.is_using_hwdec) == 12

    # High-core CPU (20 cores): spills exactly 4 excess cells, preferring new ones
    mocker.patch("gridplayer.mpv_player.renderer.os.cpu_count", return_value=20)
    service._rebalance_hwdec(all_players)
    assert sum(1 for p in all_players if p.is_using_hwdec) == PROACTIVE_HWDEC_MAX_VIDEOS
    assert all(p.is_using_hwdec for p in playing)
    assert all(p.spilled for p in new_cells)
