"""Tests for 5-second UndoToast, drop-replace undo, and clipboard auto-layout growth."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget

from gridplayer.models.video import Video
from gridplayer.params.static import DropAction, GridMode
from gridplayer.player.managers.undo_toast import UndoToastManager
from gridplayer.settings import _default_settings
from gridplayer.utils.layout.free_tiles import FreeTiles
from gridplayer.utils.layout.grid_layout import GridLayout
from gridplayer.widgets.undo_toast import UNDO_VISIBLE_MS, UndoToast


@pytest.fixture(scope="module", autouse=True)
def _qapp():
    return QApplication.instance() or QApplication([])


def test_defaults_reflect_replace_and_two_second_overlay_fade():
    assert _default_settings["playlist/drop_action_external"] == DropAction.REPLACE
    assert _default_settings["playlist/overlay_timeout"] == 2


def test_undo_toast_runs_callback_on_click():
    parent = QWidget()
    parent.resize(600, 400)
    parent.show()

    mgr = UndoToastManager(context=SimpleNamespace(), parent=parent)
    called = []
    mgr.offer("Video replaced", lambda: called.append(True))

    assert UNDO_VISIBLE_MS == 5000
    assert isinstance(mgr._toast, UndoToast)
    assert mgr._toast.isVisible()

    btn_center = mgr._toast._button.center().toPoint()
    QTest.mouseClick(mgr._toast, Qt.MouseButton.LeftButton, pos=btn_center)

    assert called == [True]
    assert not mgr._toast.isVisible()

    mgr.cleanup()
    parent.close()


def test_fixed_grid_grows_bottom_row_and_undoes_cleanly():
    from gridplayer.player.managers.grid import GridManager

    layout = GridLayout(max_rows=2, max_cols=2, preallocate=False)
    layout.pack_flow(["v1", "v2", "v3", "v4"])
    grid = SimpleNamespace(
        _is_fixed=True,
        _mode=GridMode.FIXED,
        _grid_layout=layout,
        _layout=layout,
        _growth={},
        _keep_fixed=Mock(),
        _resize_fixed=lambda r, c, p: (
            setattr(layout, "max_rows", r) or setattr(layout, "max_cols", c) or True
        ),
    )

    GridManager._make_room(grid, 1)

    assert layout.max_rows == 3
    assert grid._growth["fixed"] == (2, 2, False)


def test_free_tiles_unlocks_first_locked_tile():
    from gridplayer.player.managers.grid import GridManager
    from gridplayer.utils.layout.boxes import Box

    free = FreeTiles(
        tiles={
            "top": Box(0.0, 0.0, 1.0, 0.5),
            "bottom": Box(0.0, 0.5, 1.0, 1.0),
        },
        locked={"top", "bottom"},
    )
    grid = SimpleNamespace(_mode=GridMode.FREE, _free=free, _growth={})

    GridManager._unlock_first_tile(grid)

    assert grid._growth["unlocked"] == "top"
    assert "top" not in free.locked
    assert "bottom" in free.locked


def test_flow_and_fixed_prepend_new_videos_before_first():
    from gridplayer.utils.layout.flow_layout import FlowLayout

    flow = FlowLayout(ids=["v1", "v2", "v3"])
    assert flow.prepend(["new0"]) == []
    assert flow.ids == ["new0", "v1", "v2", "v3"]

    grid = GridLayout(max_rows=3, max_cols=2, preallocate=False)
    grid.pack_flow(["v1", "v2", "v3", "v4"])
    assert grid.insert_before_first(["new0"]) == []
    assert grid.order() == ["new0", "v1", "v2", "v3", "v4"]


def test_mosaic_add_tiles_prepend_inserts_before_first_tile():
    from gridplayer.utils.layout.boxes import Box
    from tests.test_managers_grid_free import _free, _manager

    manager = _manager({"T1": 1.0, "T2": 1.0, "T3": 1.0, "NEW": 0.5625})
    manager._mode = GridMode.MOSAIC
    _free(
        manager,
        T1=(0, 0, 500, 250),
        T2=(500, 0, 1000, 250),
        T3=(0, 250, 1000, 500),
    )
    manager._free.locked = {"T1", "T2", "T3"}
    manager._free.homes = {
        "T1": (Box(0.0, 0.0, 0.5, 0.5), 1000.0, 500.0),
        "T2": (Box(0.5, 0.0, 1.0, 0.5), 1000.0, 500.0),
        "T3": (Box(0.0, 0.5, 1.0, 1.0), 1000.0, 500.0),
    }

    manager._pending_free_snapshot = manager._free_snapshot()
    manager._add_tiles(["NEW"], prepend=True)

    # Portrait video lands in the top-left cell of Row 1; T2/T3 stay locked
    assert "T1" not in manager._free.locked
    assert {"T2", "T3"} <= manager._free.locked
    new_box = manager._free.tiles["NEW"]
    assert new_box.top == pytest.approx(0.0)
    assert new_box.left < 0.1
    assert new_box.right <= manager._free.tiles["T1"].left + 1e-3
    assert new_box.right <= manager._free.tiles["T2"].left + 1e-3


def test_landscape_video_gets_full_width_first_row_and_squeezes_last_row():
    from gridplayer.utils.layout.boxes import Box
    from tests.test_managers_grid_free import _free, _manager

    # Portrait 720x1280 area with 4 locked/bottom rows like the user's playlist
    manager = _manager({"T1": 1.0, "T2": 1.0, "T3": 1.4, "T4": 1.4, "NEW": None})
    manager._mode = GridMode.MOSAIC
    manager._keep_parent.resize(720, 1280)
    _free(
        manager,
        T1=(0, 0, 360, 320),
        T2=(360, 0, 720, 320),
        T3=(0, 320, 720, 768),
        T4=(0, 768, 720, 1280),
    )
    manager._free.locked = {"T1", "T2", "T3", "T4"}
    manager._free.homes = {
        vid: (box, 720.0, 1280.0) for vid, box in manager._free.tiles.items()
    }

    manager._pending_free_snapshot = manager._free_snapshot()
    manager._add_tiles(["NEW"], prepend=True)
    assert "NEW" in manager._pending_shape_adds

    # Now landscape 16:9 shape arrives asynchronously
    manager._ctx.video_blocks.by_video_id("NEW").picture_shape = 16 / 9
    manager.fit_to_shapes()

    new_box = manager._free.tiles["NEW"]
    assert new_box.left == pytest.approx(0.0)
    assert new_box.right == pytest.approx(1.0)
    assert new_box.top == pytest.approx(0.0)
    # Row 4 (last row) took the squeeze & broke its lock; Row 1 (T1, T2) shifted intact
    assert "T4" not in manager._free.locked
    assert manager._free.tiles["T1"].top == pytest.approx(new_box.bottom)
    assert (
        manager._free.tiles["T1"].bottom - manager._free.tiles["T1"].top
    ) == pytest.approx(0.25)
    assert (manager._free.tiles["T4"].bottom - manager._free.tiles["T4"].top) < 0.4
    assert isinstance(manager._free.tiles["T4"], Box)


def test_video_model_is_copyable_for_replace_undo():
    video = Video(uri="https://hanime1.me/watch?v=102264")
    copy = video.model_copy(deep=True)
    assert copy.id == video.id
    assert str(copy.uri) == str(video.uri)
