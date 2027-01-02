"""Slideshow mode: 1-4 video orientation-aware shuffle bag, layout fill, and pin."""

from types import SimpleNamespace
from unittest.mock import Mock

from PyQt6.QtCore import QEvent, QPoint, Qt
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtWidgets import QWidget

from gridplayer.player.manager import Commands, Context
from gridplayer.player.managers.slideshow import (
    SLIDESHOW_MAX_FRACTION,
    SLIDESHOW_MIN_FRACTION,
    SLIDESHOW_TICK_MS,
    SlideshowManager,
    best_fill_score,
    choose_landscape_batch_size,
    choose_slideshow_boxes,
)
from gridplayer.player.managers.video_blocks import VideoBlocks
from gridplayer.widgets.window_controls import WindowControlsOverlay


def _make_fake_block(video_id: str, shape: float, length_ms: int = 10_000):
    params = SimpleNamespace(is_paused=False, rate=1.0)
    block = SimpleNamespace(
        id=f"inst-{video_id}",
        video_id=video_id,
        video_params=params,
        picture_shape=shape,
        is_video_initialized=True,
        is_playable=True,
        is_live=False,
        video_driver=SimpleNamespace(length=length_ms),
        hidden=False,
        seek_calls=[],
    )

    def _set_pause(val: bool):
        params.is_paused = val

    def _hide():
        block.hidden = True

    def _show():
        block.hidden = False

    def _seek(ms: int):
        block.seek_calls.append(ms)

    block.set_pause = _set_pause
    block.hide = _hide
    block.show = _show
    block.seek = _seek
    return block


def _make_slideshow(blocks, *, width=1920, height=1080):
    parent = QWidget()
    parent.resize(width, height)
    parent.show()

    vb_registry = VideoBlocks()
    for block in blocks:
        vb_registry.append(block)

    ctx = Context()
    ctx.video_blocks = vb_registry
    ctx.is_single_mode = False
    ctx.commands = Commands()
    ctx.commands.toggle_single_video = Mock()

    manager = SlideshowManager(context=ctx, parent=parent)
    return parent, manager


def test_layout_chooses_zero_black_bar_2x2_on_16_9_and_3_stack_on_9_16():
    shapes_4 = [16 / 9] * 4
    boxes_4 = choose_slideshow_boxes(shapes_4, 1920, 1080)
    assert len(boxes_4) == 4
    assert best_fill_score(shapes_4, 1920, 1080) > 0.99
    # 2x2 grid has both left=0.5 and top=0.5 cells
    assert any(b.left == 0.5 and b.top == 0.5 for b in boxes_4)

    shapes_3 = [16 / 9] * 3
    boxes_3 = choose_slideshow_boxes(shapes_3, 1080, 1920)
    assert len(boxes_3) == 3
    # 3 stacked rows on vertical 9:16 screen -> every box spans full width
    assert all(b.left == 0.0 and b.right == 1.0 for b in boxes_3)
    assert best_fill_score(shapes_3, 1080, 1920) > 0.93


def test_landscape_batch_size_avoids_high_black_bar_counts():
    shapes = [16 / 9] * 4

    # On 16:9 screen: 1 (100%), 4 (100%), 3 (67%) are viable; 2 (50%) is filtered out
    picked_16_9 = {choose_landscape_batch_size(shapes, 1920, 1080) for _ in range(80)}
    assert 2 not in picked_16_9
    assert picked_16_9 <= {1, 3, 4}

    # On 9:16 vertical screen: 1 lone landscape (32%) is filtered out
    picked_9_16 = {choose_landscape_batch_size(shapes, 1080, 1920) for _ in range(80)}
    assert 1 not in picked_9_16
    assert picked_9_16 <= {2, 3, 4}


def test_shuffle_bag_visits_every_video_once_per_round_and_keeps_portrait_solo():
    blocks = [
        _make_fake_block("p1", 9 / 16),
        _make_fake_block("p2", 9 / 16),
        _make_fake_block("l1", 16 / 9),
        _make_fake_block("l2", 16 / 9),
        _make_fake_block("l3", 16 / 9),
        _make_fake_block("l4", 16 / 9),
        _make_fake_block("l5", 16 / 9),
    ]
    portrait_ids = {"p1", "p2"}

    parent, manager = _make_slideshow(blocks, width=1920, height=1080)
    try:
        manager.slideshow_on()

        # Run through 3 full rounds
        for _ in range(3):
            seen: list[str] = []
            while len(seen) < len(blocks):
                batch = list(manager._current_ids)
                assert 1 <= len(batch) <= 4
                if any(vid in portrait_ids for vid in batch):
                    assert len(batch) == 1
                else:
                    assert all(vid not in portrait_ids for vid in batch)
                seen.extend(batch)
                if len(seen) < len(blocks):
                    manager._advance_slide()

            assert sorted(seen) == sorted(b.video_id for b in blocks)
            # Trigger start of next round
            manager._advance_slide()
    finally:
        manager.cleanup()
        parent.close()


def test_slideshow_plays_30_to_80_percent_and_pin_freezes_advancement():
    blocks = [
        _make_fake_block("v1", 16 / 9, length_ms=10_000),
        _make_fake_block("v2", 16 / 9, length_ms=10_000),
        _make_fake_block("v3", 16 / 9, length_ms=10_000),
        _make_fake_block("v4", 16 / 9, length_ms=10_000),
        _make_fake_block("v5", 16 / 9, length_ms=10_000),
    ]
    blocks[0].video_params.is_paused = True

    parent, manager = _make_slideshow(blocks, width=1920, height=1080)
    try:
        manager.slideshow_on()
        initial_ids = list(manager._current_ids)

        for vid in initial_ids:
            frac = manager._target_fractions[vid]
            assert SLIDESHOW_MIN_FRACTION <= frac <= SLIDESHOW_MAX_FRACTION

        # Pin the current slide: even after 20 seconds of ticks, it must NOT advance
        manager.toggle_pin()
        assert manager._is_frozen is True
        for _ in range(80):
            manager._on_tick()
        assert manager._current_ids == initial_ids

        # Unpin: once ticks surpass 80% of 10s (8000ms), it advances to next batch
        manager.toggle_pin()
        assert manager._is_frozen is False
        for _ in range(int(9000 / SLIDESHOW_TICK_MS) + 2):
            manager._on_tick()
            if manager._current_ids != initial_ids:
                break
        assert manager._current_ids != initial_ids

        # Turning off slideshow restores previous pause state
        manager.slideshow_off()
        assert manager._ctx.is_slideshow_mode is False
        assert blocks[0].video_params.is_paused is True
        assert blocks[1].video_params.is_paused is False
    finally:
        manager.cleanup()
        parent.close()


def test_window_controls_places_slideshow_button_left_of_pin():
    parent = QWidget()
    controls = WindowControlsOverlay(parent, show_stay_on_top=True)
    clicked = []
    controls.slideshow_clicked.connect(lambda: clicked.append(True))

    try:
        assert "slideshow" in controls._button_rects
        assert "stay_on_top" in controls._button_rects
        assert (
            controls._button_rects["slideshow"].right()
            < controls._button_rects["stay_on_top"].left()
        )

        controls.set_slideshow_state(True, is_pinned=True)
        assert controls.is_slideshow_state is True
        assert controls.is_slideshow_pinned_state is True

        center = controls._button_rects["slideshow"].center()
        press = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            center,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        release = QMouseEvent(
            QEvent.Type.MouseButtonRelease,
            center,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        controls.mousePressEvent(press)
        controls.mouseReleaseEvent(release)
        assert clicked == [True]
    finally:
        controls.close()
        parent.close()


def test_slideshow_nav_buttons_and_preserves_playback_progress(monkeypatch):
    blocks = [
        _make_fake_block("a1", 9 / 16, length_ms=10_000),
        _make_fake_block("a2", 9 / 16, length_ms=10_000),
        _make_fake_block("a3", 9 / 16, length_ms=10_000),
    ]
    parent, manager = _make_slideshow(blocks, width=800, height=600)
    inside_pos = parent.mapToGlobal(QPoint(400, 300))
    outside_pos = parent.mapToGlobal(QPoint(-100, -100))
    cursor_pos = [outside_pos]

    monkeypatch.setattr(
        "gridplayer.player.managers.slideshow.QCursor.pos", lambda: cursor_pos[0]
    )
    monkeypatch.setattr(
        "gridplayer.player.managers.slideshow.QApplication.activeWindow",
        lambda: parent,
    )

    try:
        # Before slideshow mode: nav buttons do not exist / are not visible
        assert manager._prev_btn is None
        assert manager._next_btn is None

        manager.slideshow_on()
        first_slide = list(manager._current_ids)

        # Videos resume from current progress without seeking back to 0
        assert all(len(b.seek_calls) == 0 for b in blocks)

        # Pointer outside window -> nav arrows MUST NOT be visible
        assert manager._prev_btn is None or not manager._prev_btn.isVisible()
        assert manager._next_btn is None or not manager._next_btn.isVisible()

        # Pointer enters window -> nav arrows appear
        cursor_pos[0] = inside_pos
        manager._sync_nav_buttons()

        assert manager._prev_btn is not None
        assert manager._next_btn is not None
        assert manager._prev_btn.isVisible()
        assert manager._next_btn.isVisible()
        assert manager._pin_btn is not None
        assert manager._pin_btn.isVisible()
        assert manager._pin_btn.is_pinned is False

        # Clicking bottom-right pin button pins and unpins slideshow
        pin_center = manager._pin_btn.rect().center().toPointF()
        for expected in (True, False):
            manager._pin_btn.mousePressEvent(
                QMouseEvent(
                    QEvent.Type.MouseButtonPress,
                    pin_center,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            manager._pin_btn.mouseReleaseEvent(
                QMouseEvent(
                    QEvent.Type.MouseButtonRelease,
                    pin_center,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            assert manager._is_frozen is expected
            assert manager._pin_btn.is_pinned is expected
        assert manager._prev_btn.is_nav_enabled is False
        assert manager._next_btn.is_nav_enabled is True

        # Pointer leaves window -> nav arrows hide immediately
        cursor_pos[0] = outside_pos
        manager._sync_nav_buttons()
        assert not manager._prev_btn.isVisible()
        assert not manager._next_btn.isVisible()

        # Pointer back inside window -> arrows reappear and work
        cursor_pos[0] = inside_pos
        manager._sync_nav_buttons()
        assert manager._prev_btn.isVisible()
        assert manager._next_btn.isVisible()
        assert manager._pin_btn is not None
        assert manager._pin_btn.isVisible()
        assert manager._pin_btn.is_pinned is False

        # Clicking bottom-right pin button pins and unpins slideshow
        pin_center = manager._pin_btn.rect().center().toPointF()
        for expected in (True, False):
            manager._pin_btn.mousePressEvent(
                QMouseEvent(
                    QEvent.Type.MouseButtonPress,
                    pin_center,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            manager._pin_btn.mouseReleaseEvent(
                QMouseEvent(
                    QEvent.Type.MouseButtonRelease,
                    pin_center,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            assert manager._is_frozen is expected
            assert manager._pin_btn.is_pinned is expected

        # Clicking right arrow moves to next slide and enables left arrow
        next_center = manager._next_btn.rect().center().toPointF()
        manager._next_btn.mousePressEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonPress,
                next_center,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        manager._next_btn.mouseReleaseEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonRelease,
                next_center,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        second_slide = list(manager._current_ids)
        assert second_slide != first_slide
        assert manager._prev_btn.is_nav_enabled is True

        # Clicking left arrow returns to exact previous slide
        prev_center = manager._prev_btn.rect().center().toPointF()
        manager._prev_btn.mousePressEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonPress,
                prev_center,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        manager._prev_btn.mouseReleaseEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonRelease,
                prev_center,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        assert manager._current_ids == first_slide
        assert manager._prev_btn.is_nav_enabled is False

        # Clicking right arrow again returns to second_slide from history
        manager.next_slide()
        assert manager._current_ids == second_slide
        assert all(len(b.seek_calls) == 0 for b in blocks)

        # Exiting slideshow mode hides both edge arrow buttons
        manager.slideshow_off()
        assert not manager._prev_btn.isVisible()
        assert not manager._next_btn.isVisible()
    finally:
        manager.cleanup()
        parent.close()


def test_slideshow_enforces_background_videos_stay_paused():
    blocks = [
        _make_fake_block("p1", 9 / 16, length_ms=10_000),
        _make_fake_block("p2", 9 / 16, length_ms=10_000),
        _make_fake_block("p3", 9 / 16, length_ms=10_000),
    ]
    parent, manager = _make_slideshow(blocks, width=800, height=600)
    try:
        manager.slideshow_on()
        shown = set(manager._current_ids)
        hidden_blocks = [b for b in blocks if b.video_id not in shown]
        assert len(hidden_blocks) == 2
        assert all(b.video_params.is_paused for b in hidden_blocks)

        # Simulate a background video finishing load and unpausing while pinned
        manager.toggle_pin()
        hidden_blocks[0].video_params.is_paused = False
        manager._on_tick()
        assert hidden_blocks[0].video_params.is_paused is True
    finally:
        manager.cleanup()
        parent.close()


def test_slideshow_remembers_order_and_resumes_after_exiting():
    blocks = [
        _make_fake_block("p1", 9 / 16, length_ms=10_000),
        _make_fake_block("p2", 9 / 16, length_ms=10_000),
        _make_fake_block("p3", 9 / 16, length_ms=10_000),
        _make_fake_block("p4", 9 / 16, length_ms=10_000),
    ]
    parent, manager = _make_slideshow(blocks, width=800, height=600)
    try:
        manager.slideshow_on()
        first = list(manager._current_ids)
        manager.next_slide()
        second = list(manager._current_ids)
        remaining_deck = list(manager._deck)
        assert len(remaining_deck) == 2

        # Exit slideshow mid-round, then re-enter
        manager.slideshow_off()
        assert manager._ctx.is_slideshow_mode is False

        manager.slideshow_on()
        # Resumes right at the slide we left off on, with the exact remaining deck
        assert manager._current_ids == second
        assert manager._deck == remaining_deck

        # Continuing through the remaining deck finishes the round without repeats
        manager.next_slide()
        third = list(manager._current_ids)
        manager.next_slide()
        fourth = list(manager._current_ids)
        assert sorted(first + second + third + fourth) == ["p1", "p2", "p3", "p4"]

        # Closing playlist resets remembered slideshow deck
        manager.on_playlist_closed()
        assert manager._deck == []
        assert manager._resume_batch is None
    finally:
        manager.cleanup()
        parent.close()


def test_slideshow_starts_from_current_single_mode_video():
    blocks = [
        _make_fake_block("v1", 16 / 9, length_ms=10_000),
        _make_fake_block("v2", 16 / 9, length_ms=10_000),
        _make_fake_block("v3", 16 / 9, length_ms=10_000),
    ]
    parent, manager = _make_slideshow(blocks, width=1920, height=1080)
    manager._ctx.is_single_mode = True
    manager._ctx.commands.single_mode_video = lambda: blocks[1]

    def _exit_single():
        manager._ctx.is_single_mode = False

    manager._ctx.commands.toggle_single_video = _exit_single

    try:
        manager.slideshow_on()
        assert manager._ctx.is_single_mode is False
        assert manager._current_ids == ["v2"]
        assert "v2" not in manager._deck
        assert sorted(manager._deck) == ["v1", "v3"]
    finally:
        manager.cleanup()
        parent.close()


def test_library_random_pool_loads_only_1_to_4_blocks_and_persists_round(
    tmp_path, monkeypatch
):
    import contextlib

    from gridplayer.settings import Settings
    from gridplayer.utils.video_library import LibraryVideo

    monkeypatch.setenv("GP_USER_DATA_DIR", str(tmp_path))
    Settings().reset("library/slideshow_state")

    entries: list[LibraryVideo] = []
    shapes: dict[str, float] = {}
    for idx in range(10):
        p = tmp_path / f"clip_{idx}.mp4"
        p.write_bytes(b"mp4")
        key = f"k{idx}"
        is_p = idx < 3
        shapes[str(p)] = 9 / 16 if is_p else 16 / 9
        entries.append(LibraryVideo(key=key, path=p, title=f"Clip {idx}"))

    monkeypatch.setattr(
        "gridplayer.player.managers.slideshow.get_video_shape",
        lambda path, probe=True: shapes.get(str(path)),
    )

    def _make_pool_manager():
        parent = QWidget()
        parent.resize(1920, 1080)
        parent.show()

        vb_registry = VideoBlocks()
        ctx = Context()
        ctx.video_blocks = vb_registry
        ctx.is_single_mode = False
        ctx.commands = Commands()
        ctx.commands.toggle_single_video = Mock()

        @contextlib.contextmanager
        def _batch():
            yield

        def _add_blocks(videos):
            added = []
            for v in videos:
                shape = shapes.get(str(v.uri), 16 / 9)
                blk = _make_fake_block(str(v.id), shape)
                vb_registry.append(blk)
                added.append(blk)
            return added

        def _remove_blocks(video_ids):
            for vid in list(video_ids):
                blk = vb_registry.by_video_id(vid)
                if blk is not None:
                    vb_registry.remove(blk)

        ctx.commands.video_count_batch = _batch
        ctx.commands.add_video_blocks = _add_blocks
        ctx.commands.remove_video_blocks = _remove_blocks

        return parent, SlideshowManager(context=ctx, parent=parent), vb_registry

    parent1, mgr1, reg1 = _make_pool_manager()
    try:
        mgr1.start_library_random(entries)
        # Performance: ONLY 1-4 VideoBlocks instantiated out of 10 library videos!
        assert 1 <= len(reg1) <= 4
        first_keys = list(mgr1._current_keys)

        # Orientation rule: portrait solo, multi-video all landscape
        if any(k in {"k0", "k1", "k2"} for k in first_keys):
            assert len(first_keys) == 1
        else:
            assert all(k not in {"k0", "k1", "k2"} for k in first_keys)

        mgr1.next_slide()
        assert 1 <= len(reg1) <= 4
        second_keys = list(mgr1._current_keys)
        remaining_before_exit = list(mgr1._deck)

        # Exit pool mode -> closes temporary blocks and persists state
        mgr1.slideshow_off()
        assert len(reg1) == 0
    finally:
        mgr1.cleanup()
        parent1.close()

    # Fresh manager (simulating app restart) continues right where previous left off
    parent2, mgr2, reg2 = _make_pool_manager()
    try:
        mgr2.start_library_random(entries)
        assert mgr2._current_keys == second_keys
        assert mgr2._deck == remaining_before_exit
        assert 1 <= len(reg2) <= 4
    finally:
        mgr2.cleanup()
        parent2.close()
        Settings().reset("library/slideshow_state")


def test_pin_button_clears_bottom_video_progress_bar():
    from PyQt6.QtCore import QPoint

    from gridplayer.widgets.slideshow_nav import SlideshowPinButton

    parent = QWidget()
    parent.resize(672, 1281)
    parent.show()

    pin_btn = SlideshowPinButton(parent)
    try:
        pin_btn.show_over_parent(is_pinned=False)
        top_left = parent.mapToGlobal(QPoint(0, 0))
        bottom_bar_top = top_left.y() + parent.height() - 33
        assert pin_btn.y() + pin_btn.height() <= bottom_bar_top
    finally:
        pin_btn.hide_button()
        pin_btn.deleteLater()
        parent.close()


def test_progress_bar_accepts_press_and_never_wraps_to_zero_at_right_edge():
    from PyQt6.QtCore import QEvent, QPointF, Qt
    from PyQt6.QtGui import QMouseEvent

    from gridplayer.widgets.video_overlay_elements import OverlayProgressBar

    bar = OverlayProgressBar()
    bar.resize(200, 23)
    emitted: list[float] = []
    bar.position_changed.connect(emitted.append)

    press = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        QPointF(100, 11),
        QPointF(100, 11),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    bar.mousePressEvent(press)
    assert press.isAccepted()
    assert emitted == [0.5]

    # Dragging to or past the right edge stays strictly < 1.0 (no wrap to 0)
    bar._update_position(250)
    assert 0.99 <= emitted[-1] < 1.0

    bar.close()


def test_mpv_local_file_never_marked_live_and_duration_arrives_later():
    import threading

    from gridplayer.models.video import Video
    from gridplayer.mpv_player.player import MpvPlayer, _is_local_file_uri
    from gridplayer.vlc_player.static import Media, MediaInput

    assert _is_local_file_uri(r"F:\Video\Gridplayer Temp\abc\video.mp4") is True
    assert _is_local_file_uri("file:///F:/video.mp4") is True
    assert _is_local_file_uri("https://example.com/live.m3u8") is False

    # Construct a minimal MpvPlayer shell to test _read_media and _on_duration
    player = MpvPlayer.__new__(MpvPlayer)
    from PyQt6.QtCore import QObject

    QObject.__init__(player)
    player._telling = threading.RLock()
    player._is_closing = False
    player._is_media_read = False
    player._was_live_guessed = False
    player._media = None
    player._mpv_module = SimpleNamespace(ShutdownError=RuntimeError)
    player.media_input = MediaInput(
        uri=r"F:\Video\Gridplayer Temp\abc\video.mp4",
        is_live=False,
        is_audio_only=False,
        size=(640, 360),
        video=Video(uri=r"F:\Video\Gridplayer Temp\abc\video.mp4"),
    )
    player.set_option = Mock()
    player._media_from_tracks = lambda: Media(
        length=-1, video_tracks={}, audio_tracks={}
    )

    loaded: list[Media] = []
    updated: list[Media] = []
    player.media_loaded.connect(loaded.append)
    player.tracks_changed.connect(updated.append)

    player._read_media()
    # Local file must NOT be marked as live or have loop-file disabled!
    assert player.media_input.is_live is False
    player.set_option.assert_not_called()
    assert len(loaded) == 1
    assert loaded[0].length == -1

    # Once mpv learns duration, media.length updates and tracks_changed fires
    player._on_duration("duration", 42.5)
    assert len(updated) == 1
    assert updated[0].length == 42500
    assert player.media_input.length == 42500
    assert updated[0].is_live is False


def test_activate_batch_does_not_call_set_pause_on_loading_block():
    loading_blk = _make_fake_block("v1", 16 / 9)
    loading_blk.is_video_initialized = False
    loading_blk.is_stopped = False
    loading_blk.set_pause = Mock()

    parent, manager = _make_slideshow([loading_blk])
    try:
        manager._activate_batch(["v1"], layout_seed=0)
        loading_blk.set_pause.assert_not_called()
    finally:
        manager.cleanup()
        parent.close()


def test_delete_file_retries_until_mpv_releases_handle(tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QApplication

    from gridplayer.player.managers.delete_file import DeleteFileManager

    target = tmp_path / "locked_video.mp4"
    target.write_bytes(b"mp4")

    attempts = {"count": 0}

    def _fake_move_to_trash(path, done):
        attempts["count"] += 1
        if attempts["count"] < 3:
            done(False)
            return
        path.unlink(missing_ok=True)
        done(True)

    monkeypatch.setattr(
        "gridplayer.player.managers.delete_file.move_to_trash", _fake_move_to_trash
    )
    monkeypatch.setattr(
        "gridplayer.player.managers.delete_file._TRASH_RETRY_INTERVAL_MS", 5
    )

    parent = QWidget()
    ctx = Context()
    ctx.video_blocks = VideoBlocks()
    ctx.commands = Commands()
    mgr = DeleteFileManager(context=ctx, parent=parent)

    results: list[bool] = []
    mgr._trash_with_retry(target, results.append)

    import time

    deadline = time.monotonic() + 2.0
    while not results and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.01)

    assert results == [True]
    assert attempts["count"] == 3
    assert not target.exists()
    parent.close()


def test_auto_rhythm_alternates_short_and_long_and_scales_overview():
    import random

    from gridplayer.player.managers.slideshow import (
        AUTO_OVERVIEW_MAX_S,
        AUTO_OVERVIEW_MIN_S,
        AUTO_SLIDE_MAX_S,
        AUTO_SLIDE_MIN_S,
        choose_auto_slide_duration_s,
        choose_overview_duration_s,
    )

    state = random.getstate()
    random.seed(42)
    try:
        # Short slideshow burst -> next slideshow strongly biases longer; and vice versa
        after_short = [
            choose_auto_slide_duration_s(AUTO_SLIDE_MIN_S, AUTO_SLIDE_MAX_S, 0.1)
            for _ in range(200)
        ]
        after_long = [
            choose_auto_slide_duration_s(AUTO_SLIDE_MIN_S, AUTO_SLIDE_MAX_S, 0.9)
            for _ in range(200)
        ]
        assert all(
            AUTO_SLIDE_MIN_S <= d <= AUTO_SLIDE_MAX_S for d in after_short + after_long
        )
        assert sum(after_short) / len(after_short) > sum(after_long) / len(after_long)

        # Shorter slideshow duration -> shorter grid preview; longer -> longer grid view
        ov_short = [
            choose_overview_duration_s(
                22.0,
                AUTO_SLIDE_MIN_S,
                AUTO_SLIDE_MAX_S,
                AUTO_OVERVIEW_MIN_S,
                AUTO_OVERVIEW_MAX_S,
                None,
            )
            for _ in range(200)
        ]
        ov_long = [
            choose_overview_duration_s(
                88.0,
                AUTO_SLIDE_MIN_S,
                AUTO_SLIDE_MAX_S,
                AUTO_OVERVIEW_MIN_S,
                AUTO_OVERVIEW_MAX_S,
                None,
            )
            for _ in range(200)
        ]
        assert all(
            AUTO_OVERVIEW_MIN_S <= v <= AUTO_OVERVIEW_MAX_S for v in ov_short + ov_long
        )
        assert sum(ov_short) / len(ov_short) < sum(ov_long) / len(ov_long)
    finally:
        random.setstate(state)


def test_auto_slideshow_alternates_between_slideshow_and_overview(monkeypatch):
    from gridplayer.player.managers.slideshow import SLIDESHOW_TICK_MS

    blocks = [
        _make_fake_block("p1", 9 / 16, length_ms=10_000),
        _make_fake_block("p2", 9 / 16, length_ms=10_000),
        _make_fake_block("p3", 9 / 16, length_ms=10_000),
        _make_fake_block("p4", 9 / 16, length_ms=10_000),
    ]
    parent, manager = _make_slideshow(blocks, width=800, height=600)
    monkeypatch.setattr(
        "gridplayer.player.managers.slideshow.choose_auto_slide_duration_s",
        lambda *_args: 20.0,
    )
    monkeypatch.setattr(
        "gridplayer.player.managers.slideshow.choose_overview_duration_s",
        lambda *_args: 8.0,
    )
    monkeypatch.setattr(
        "gridplayer.player.managers.slideshow.is_modal_open",
        lambda: False,
    )

    try:
        manager.toggle_auto_slideshow()
        assert manager._auto_cycle_enabled is True
        assert manager._ctx.is_slideshow_mode is True
        assert manager._auto_phase == "slideshow"
        assert manager._auto_slide_target_ms == 20_000.0

        # Mid-phase slide completion advances slides while staying in slideshow
        first_slide = list(manager._current_ids)
        for vid in first_slide:
            manager._elapsed_ms[vid] = 999_999.0
        manager._on_tick()
        assert manager._ctx.is_slideshow_mode is True
        second_slide = list(manager._current_ids)
        assert second_slide != first_slide

        # Reaching target slideshow duration (20s) enters grid overview for 8s
        manager._auto_slide_phase_ms = 20_000.0
        manager._on_tick()
        assert manager._ctx.is_slideshow_mode is False
        assert manager._auto_cycle_enabled is True
        assert manager._auto_phase == "overview"
        assert manager._resume_batch is None

        # Pause all videos -> overview countdown pauses
        for b in blocks:
            b.set_pause(True)
        elapsed_before = manager._auto_overview_elapsed_ms
        manager._on_auto_overview_tick()
        assert manager._auto_overview_elapsed_ms == elapsed_before

        # Resume videos and tick through the 8s overview -> automatically returns
        # to slideshow with a fresh slide (not repeating second_slide)
        for b in blocks:
            b.set_pause(False)
        ticks_needed = int(8000 / SLIDESHOW_TICK_MS) + 2
        for _ in range(ticks_needed):
            if manager._ctx.is_slideshow_mode:
                break
            manager._on_auto_overview_tick()

        assert manager._ctx.is_slideshow_mode is True
        assert manager._auto_phase == "slideshow"
        assert manager._current_ids != second_slide
    finally:
        manager.cleanup()
        parent.close()


def test_auto_slideshow_respects_pin_and_manual_view_switch(monkeypatch):
    blocks = [
        _make_fake_block("p1", 9 / 16, length_ms=10_000),
        _make_fake_block("p2", 9 / 16, length_ms=10_000),
        _make_fake_block("p3", 9 / 16, length_ms=10_000),
    ]
    parent, manager = _make_slideshow(blocks, width=800, height=600)
    monkeypatch.setattr(
        "gridplayer.player.managers.slideshow.choose_auto_slide_duration_s",
        lambda *_args: 20.0,
    )
    monkeypatch.setattr(
        "gridplayer.player.managers.slideshow.choose_overview_duration_s",
        lambda *_args: 8.0,
    )

    try:
        manager.toggle_auto_slideshow()
        assert manager._ctx.is_slideshow_mode is True

        # Pinning current slide freezes auto-switch to overview
        manager.toggle_pin()
        manager._auto_slide_phase_ms = 999_999.0
        manager._on_tick()
        assert manager._ctx.is_slideshow_mode is True
        assert manager._auto_phase == "slideshow"

        # Manual switch to overview keeps Random Slideshow enabled in overview phase
        manager.slideshow_off()
        assert manager._ctx.is_slideshow_mode is False
        assert manager._auto_cycle_enabled is True
        assert manager._auto_phase == "overview"

        # Manual switch back to slideshow keeps Random Slideshow enabled
        manager.slideshow_on()
        assert manager._ctx.is_slideshow_mode is True
        assert manager._auto_cycle_enabled is True
        assert manager._auto_phase == "slideshow"

        # Turning off Random Slideshow always returns to full-grid view
        manager.toggle_auto_slideshow()
        assert manager._auto_cycle_enabled is False
        assert manager._ctx.is_slideshow_mode is False
        assert manager._auto_phase == "idle"

        # Pressing it again always enters Random Slideshow on an active slide
        manager.toggle_auto_slideshow()
        assert manager._auto_cycle_enabled is True
        assert manager._ctx.is_slideshow_mode is True
        assert manager._auto_phase == "slideshow"
        assert len(manager._current_ids) >= 1
    finally:
        manager.cleanup()
        parent.close()


def test_window_controls_auto_slideshow_button_and_shortcuts():
    from gridplayer.params.actions import ACTIONS
    from gridplayer.widgets.window_controls import WindowControlsOverlay

    assert ACTIONS["Random Slideshow Mode"]["keys"] == [
        "Alt+CapsLock",
        "Global:Alt+CapsLock",
    ]
    assert ACTIONS["Slideshow Mode"]["keys"] == ["Alt+3", "Global:Alt+3"]

    parent = QWidget()
    controls = WindowControlsOverlay(parent, show_stay_on_top=True)
    try:
        assert "auto_slideshow" in controls._button_rects
        assert (
            controls._button_rects["auto_slideshow"].right()
            < controls._button_rects["slideshow"].left()
        )
        controls.set_auto_slideshow_state(True, "2/3")
        assert controls.is_auto_slideshow_state is True
        controls._update_tooltip("auto_slideshow")
        assert "2/3" in controls.toolTip()
        assert "Alt+CapsLock" in controls.toolTip()
    finally:
        controls.close()
        parent.close()


def test_slideshow_nav_buttons_skip_redundant_moves_and_raises(monkeypatch):
    from gridplayer.widgets.slideshow_nav import SlideshowNavButton, SlideshowPinButton

    parent = QWidget()
    parent.setGeometry(100, 100, 800, 600)
    parent.show()

    nav = SlideshowNavButton("left", parent)
    pin = SlideshowPinButton(parent)
    try:
        nav.show_over_parent()
        pin.show_over_parent(False)

        nav_raises = []
        pin_raises = []
        monkeypatch.setattr(nav, "raise_", lambda: nav_raises.append(1))
        monkeypatch.setattr(pin, "raise_", lambda: pin_raises.append(1))

        # Calling show_over_parent repeatedly while already visible must not
        # keep hammering DWM with raise_() calls.
        for _ in range(5):
            nav.show_over_parent()
            pin.show_over_parent(False)

        assert nav_raises == []
        assert pin_raises == []
    finally:
        nav.close()
        pin.close()
        parent.close()


def test_slideshow_off_staggers_unpause_on_dense_grid():
    blocks = [_make_fake_block(f"p{i}", 9 / 16, length_ms=10_000) for i in range(10)]
    parent, manager = _make_slideshow(blocks, width=800, height=600)
    try:
        manager.slideshow_on()
        # 1 portrait video active, 9 paused in background
        assert sum(1 for b in blocks if not b.video_params.is_paused) == 1

        # Exit back to 10-video grid -> 1 already playing + 4 unpaused immediately, 5 queued
        manager.slideshow_off()
        assert sum(1 for b in blocks if not b.video_params.is_paused) == 5
        assert len(manager._unpause_queue) == 5
        assert manager._unpause_timer.isActive()

        # Flush remaining batches -> all 10 playing cleanly
        manager._flush_unpause_batch()
        assert sum(1 for b in blocks if not b.video_params.is_paused) == 9
        manager._flush_unpause_batch()
        assert sum(1 for b in blocks if not b.video_params.is_paused) == 10
        assert not manager._unpause_timer.isActive()

        # Re-entering slideshow mid-stagger cancels pending unpauses
        manager.slideshow_on()
        manager.slideshow_off()
        assert len(manager._unpause_queue) == 5
        manager.slideshow_on()
        assert manager._unpause_queue == []
        assert not manager._unpause_timer.isActive()
    finally:
        manager.cleanup()
        parent.close()


def test_range_slider_formats_and_clamps_values():
    from gridplayer.widgets.settings_controls import RangeSlider

    slider = RangeSlider(5, 300, step=5)
    try:
        slider.set_value_str("20-90")
        assert slider.value_str() == "20-90"
        assert slider.formatted_text() == "20s - 1m 30s"

        slider.set_value_str("120-30")  # reversed -> auto-sorted
        assert slider.value_str() == "30-120"
        assert slider.formatted_text() == "30s - 2m"

        slider.set_value_str("1-999")  # out of bounds -> clamped
        assert slider.value_str() == "5-300"
    finally:
        slider.close()
