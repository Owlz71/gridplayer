"""Default playlists folder and date-named quick save / save-as."""

from datetime import datetime
from unittest.mock import MagicMock, Mock

from PyQt6.QtWidgets import QWidget

from gridplayer.models.grid_state import GridState
from gridplayer.models.video import Video
from gridplayer.player.manager import Commands, Context
from gridplayer.player.managers.playlist import PlaylistManager


def _make_playlist_manager(tmp_path, monkeypatch):
    monkeypatch.setenv("GP_USER_DATA_DIR", str(tmp_path))

    parent = QWidget()

    ctx = Context()
    ctx.commands = Commands()
    ctx.commands.forget_bookmarks_of_cells_gone = Mock()
    ctx.commands.forget_left_lists = Mock()
    demo_video = tmp_path / "demo.mp4"
    demo_video.write_bytes(b"")
    video = Video(uri=demo_video)
    block = Mock(video_id=str(video.id), video_params=video)

    ctx.commands.layout_order = lambda: [str(video.id)]
    ctx.commands.bookmarks_to_save = lambda: None
    ctx.commands.lists_to_save = lambda: None
    ctx.video_blocks = MagicMock()
    ctx.video_blocks.__iter__.return_value = iter([block])
    ctx.video_blocks.videos = [video]
    ctx.video_blocks.blocks_for_ids = lambda ids: [block] if ids else []
    ctx.grid_state = GridState()
    ctx.window_state = Mock(return_value=None)
    ctx.snapshots = {}
    ctx.is_single_mode = False
    ctx.active_block = None

    manager = PlaylistManager(context=ctx, parent=parent)
    return parent, manager, tmp_path / "playlists"


def test_save_playlist_saves_directly_to_default_dir_with_today_date(
    tmp_path, monkeypatch
):
    parent, manager, playlists_dir = _make_playlist_manager(tmp_path, monkeypatch)
    try:
        today = datetime.now().astimezone().date().isoformat()
        assert manager.cmd_save_playlist() is True

        expected = playlists_dir / f"{today}.gpls"
        assert expected.is_file()
        assert manager._saved_playlist_path == expected

        # A second unsaved playlist on the same day gets a (2) suffix instead of overwriting
        manager._saved_playlist_path = None
        assert manager.cmd_save_playlist() is True

        expected_second = playlists_dir / f"{today} (2).gpls"
        assert expected_second.is_file()
        assert manager._saved_playlist_path == expected_second
    finally:
        parent.close()


def test_save_playlist_as_prompts_name_only_with_date_default(
    tmp_path, monkeypatch, mocker
):
    parent, manager, playlists_dir = _make_playlist_manager(tmp_path, monkeypatch)
    try:
        today = datetime.now().astimezone().date().isoformat()

        get_name = mocker.patch(
            "gridplayer.player.managers.playlist.QCustomTextInput.get_name",
            return_value=today,
        )

        assert manager.cmd_save_playlist_as() is True
        get_name.assert_called_once()
        assert get_name.call_args.kwargs["initial_value"] == today
        assert (playlists_dir / f"{today}.gpls").is_file()

        # Custom name saves into the same default folder without asking for a path
        get_name.reset_mock()
        get_name.return_value = "My Favorite"

        assert manager.cmd_save_playlist_as() is True
        assert get_name.call_args.kwargs["initial_value"] == f"{today} (2)"
        assert (playlists_dir / "My Favorite.gpls").is_file()
    finally:
        parent.close()


def test_save_playlist_as_cancel_does_not_write(tmp_path, monkeypatch, mocker):
    parent, manager, playlists_dir = _make_playlist_manager(tmp_path, monkeypatch)
    try:
        mocker.patch(
            "gridplayer.player.managers.playlist.QCustomTextInput.get_name",
            return_value=None,
        )

        assert manager.cmd_save_playlist_as() is False
        assert list(playlists_dir.glob("*.gpls")) == []
    finally:
        parent.close()
