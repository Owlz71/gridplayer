"""Local video library discovery, two-step trash confirmation, and forever retention."""

from __future__ import annotations

import json
from pathlib import Path

from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtWidgets import QWidget

from gridplayer.settings import _default_settings
from gridplayer.utils import stream_cache
from gridplayer.utils.video_library import (
    LibraryVideo,
    discover_library_videos,
)
from gridplayer.widgets.library_view import LibraryVideoCard, LibraryView


def test_stream_cache_retention_defaults_to_forever():
    assert _default_settings["streaming/cache_retention_days"] == 0


def test_discover_library_videos_collects_playlists_and_cached_streams(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("GP_USER_DATA_DIR", str(tmp_path))

    # 1. Local video referenced in a saved playlist under playlists/
    vid_a = tmp_path / "clip_a.mp4"
    vid_a.write_bytes(b"fake-mp4-a")

    playlists_dir = tmp_path / "playlists"
    playlists_dir.mkdir(parents=True, exist_ok=True)
    pl_file = playlists_dir / "2026-12-31.gpls"
    pl_file.write_text(
        json.dumps({"videos": [{"uri": str(vid_a), "title": "Clip A"}]}),
        encoding="utf-8",
    )

    # 2. Cached stream in stream_cache_dir()
    cache_root = tmp_path / "cache" / "streams"
    entry_dir = cache_root / "entry_1"
    entry_dir.mkdir(parents=True, exist_ok=True)
    cached_vid = entry_dir / "video.mp4"
    cached_vid.write_bytes(b"fake-cached-stream")
    (entry_dir / stream_cache.META_FILENAME).write_text(
        json.dumps(
            {
                "version": stream_cache.META_VERSION,
                "url": "https://example.com/stream.mp4",
                "title": "Cached Stream Title",
                "video_file": "video.mp4",
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(stream_cache, "stream_cache_dir", lambda *_: cache_root)

    found = discover_library_videos()
    by_title = {item.title: item for item in found}

    assert "Clip A" in by_title
    assert by_title["Clip A"].path == vid_a
    assert by_title["Clip A"].playlists == ("2026-12-31",)

    assert "Cached Stream Title" in by_title
    assert by_title["Cached Stream Title"].path == cached_vid
    assert by_title["Cached Stream Title"].cache_entry_dir == entry_dir
    assert by_title["Cached Stream Title"].open_uri == "https://example.com/stream.mp4"


def test_library_card_two_step_trash_confirm_and_cancel():
    entry = LibraryVideo(
        key="k1",
        path=Path("C:/videos/demo.mp4"),
        title="Demo Clip",
        file_size=1024 * 1024,
    )
    card = LibraryVideoCard(entry)
    opened = []
    confirmed = []
    card.open_requested.connect(opened.append)
    card.delete_confirmed.connect(confirmed.append)

    try:
        # Step 1: Hover -> click top-right small trash -> arms card (no delete yet)
        card._hovered = True
        small_center = card._small_trash_rect().center()
        card.mousePressEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonPress,
                small_center,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        assert card.is_armed is True
        assert confirmed == []
        assert opened == []

        # Clicking outside large center trash cancels armed state
        corner_pos = card._thumb_rect().topLeft()
        card.mousePressEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonPress,
                corner_pos,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        assert card.is_armed is False
        assert confirmed == []

        # Re-arm and click center large trash -> confirms deletion
        card.mousePressEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonPress,
                small_center,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        assert card.is_armed is True

        large_center = card._large_trash_rect().center()
        card.mousePressEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonPress,
                large_center,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        assert confirmed == [card]
    finally:
        card.close()


def test_library_view_removes_card_after_recycle_bin_delete(
    tmp_path, monkeypatch, mocker
):
    monkeypatch.setenv("GP_USER_DATA_DIR", str(tmp_path))

    vid = tmp_path / "sample.mp4"
    vid.write_bytes(b"video-data")
    playlists_dir = tmp_path / "playlists"
    playlists_dir.mkdir(parents=True, exist_ok=True)
    (playlists_dir / "list.gpls").write_text(
        json.dumps({"videos": [{"uri": str(vid)}]}), encoding="utf-8"
    )

    trashed = []

    def _fake_move_to_trash(path, done):
        trashed.append(path)
        done(True)

    mocker.patch("gridplayer.utils.video_library.move_to_trash", _fake_move_to_trash)
    mocker.patch(
        "gridplayer.widgets.library_view.extract_local_video_thumbnail",
        return_value=None,
    )

    host = QWidget()
    host.resize(900, 600)
    view = LibraryView(parent=host)
    view.resize(900, 600)
    try:
        view.refresh()
        # Switch to All Videos tab to delete the video card
        view._tab_videos_btn.click()
        assert len(view._card_order) == 1
        card = view._card_order[0]

        # Arm then confirm delete
        card.set_armed(True)
        large_center = card._large_trash_rect().center()
        card.mousePressEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonPress,
                large_center,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )

        assert trashed == [vid]
        assert len(view._card_order) == 0
    finally:
        view.cleanup()
        host.close()


def test_library_view_full_random_3_per_row_and_ctrl_wheel_zoom(
    tmp_path, monkeypatch, mocker
):
    from PyQt6.QtCore import QPoint, QPointF
    from PyQt6.QtGui import QWheelEvent

    monkeypatch.setenv("GP_USER_DATA_DIR", str(tmp_path))

    videos = []
    for idx in range(4):
        vid = tmp_path / f"v{idx}.mp4"
        vid.write_bytes(b"mp4")
        videos.append({"uri": str(vid)})

    playlists_dir = tmp_path / "playlists"
    playlists_dir.mkdir(parents=True, exist_ok=True)
    (playlists_dir / "all.gpls").write_text(
        json.dumps({"videos": videos}), encoding="utf-8"
    )

    mocker.patch(
        "gridplayer.widgets.library_view.extract_local_video_thumbnail",
        return_value=None,
    )

    host = QWidget()
    host.resize(600, 1000)
    host.show()
    view = LibraryView(parent=host)
    view.resize(600, 1000)
    view.show()

    emitted_all = []
    view.random_all_requested.connect(emitted_all.append)

    try:
        view.refresh()
        view.layout().activate()
        from PyQt6.QtWidgets import QApplication

        QApplication.processEvents()

        # Defaults to Playlists tab when playlists exist
        assert view._active_tab == "playlists"
        assert view._tab_playlists_btn.isChecked()
        assert len(view._card_order) == 1

        # Full Random button is on top row (separate from 3-per-row utility row)
        assert view._random_all_btn.y() < view._cols3_btn.y()

        # Buttons must not be clipped in portrait width
        for btn in (
            view._tab_playlists_btn,
            view._tab_videos_btn,
            view._random_all_btn,
            view._cols3_btn,
            view._refresh_btn,
        ):
            assert btn.width() >= btn.sizeHint().width()

        # Clicking "Full Random" emits all LibraryVideo entries
        view._random_all_btn.click()
        assert len(emitted_all) == 1
        assert len(emitted_all[0]) == 4

        # Switch to All Videos tab -> shows all 4 video cards
        view._tab_videos_btn.click()
        assert view._active_tab == "videos"
        assert len(view._card_order) == 4

        # Toggle "3 per row" -> exactly 3 columns fitting within portrait width
        view._cols3_btn.click()
        assert view._fixed_cols == 3
        assert view._compute_columns() == 3
        assert view._card_order[0]._card_w <= (600 - 32 - 24) // 3 + 2

        prev_w = view._card_order[0]._card_w

        # Ctrl+Wheel up zooms cards bigger and exits fixed-3 mode
        wheel_in = QWheelEvent(
            QPointF(100, 100),
            QPointF(100, 100),
            QPoint(0, 0),
            QPoint(0, 120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.ControlModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        view.wheelEvent(wheel_in)
        assert view._fixed_cols == 0
        assert not view._cols3_btn.isChecked()
        assert view._card_order[0]._card_w > prev_w
    finally:
        view.cleanup()
        host.close()
