"""The active video's file deleted, to the Recycle Bin or the Trash or
permanently, as the settings say, and every cell that had it open gone
on to its next video, as Next would put it there; a cell with no other
to go on to closed.

The cells let go of the file first: Windows moves no file that is open.
In a Flatpak or a Snap the Trash portal answers later, the player going on
meanwhile; no other file is deleted before it has.
"""

from collections.abc import Callable
from pathlib import Path

from PyQt6 import sip
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QMessageBox

from gridplayer.dialogs.messagebox import QCustomMessageBox
from gridplayer.params import env
from gridplayer.params.static import DeleteMode
from gridplayer.player.managers.base import ManagerBase
from gridplayer.settings import Settings
from gridplayer.utils import stream_cache
from gridplayer.utils.bookmarks import file_key
from gridplayer.utils.list_files import is_list_path
from gridplayer.utils.list_refresh import with_removed
from gridplayer.utils.misc import is_url
from gridplayer.utils.qt import translate
from gridplayer.utils.trash import move_to_trash

_TRASH_RETRY_INTERVAL_MS = 100
_TRASH_MAX_ATTEMPTS = 25


class DeleteFileManager(ManagerBase):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # a file on its way to the Trash, the portal not done with it yet
        self._is_deleting = False

    @property
    def commands(self):
        return {
            "is_active_deletable": self.is_active_deletable,
            "is_slideshow_active_deletable": self.is_slideshow_active_deletable,
            "delete_active_file": self.cmd_delete_active_file,
        }

    def is_slideshow_active_deletable(self) -> bool:
        return bool(
            getattr(self._ctx, "is_slideshow_mode", False)
            and self.is_active_deletable()
        )

    def _cached_entry_for(self, block) -> Path | None:
        params = block.video_params
        if params is None:
            return None
        if block.is_local_file:
            path = params.uri
            if isinstance(path, Path):
                try:
                    cache_root = stream_cache.stream_cache_dir().resolve()
                    parent = path.resolve().parent
                    if (
                        parent.parent == cache_root
                        and (parent / "meta.json").is_file()
                    ):
                        return parent
                except OSError:
                    pass
            return None
        uri = str(params.uri)
        if not is_url(uri):
            return None
        cached = stream_cache.lookup(uri)
        if cached is not None and cached.video_path.parent.is_dir():
            return cached.video_path.parent
        return None

    def is_active_deletable(self) -> bool:
        """Whether the active cell has a video file (or cached stream) to delete."""

        if self._is_deleting:
            return False

        block = self._ctx.active_block

        if block is None or block.video_params is None:
            return False

        if not block.is_local_file:
            return self._cached_entry_for(block) is not None

        params = block.video_params

        return not params.read_as_list and not is_list_path(params.uri)

    def cmd_delete_active_file(self):
        if not self.is_active_deletable():
            return

        active = self._ctx.active_block
        cache_dir = self._cached_entry_for(active)
        if cache_dir is not None:
            self._delete_cached_stream(active, cache_dir)
            return

        path = active.video_params.uri

        # gone, or on a drive unplugged: nothing done with it, not even
        # taken off its lists
        if not self._is_there(path):
            QCustomMessageBox.critical(
                self.parent(),
                translate("Delete File", "Delete File"),
                _not_deleted_txt(path.name),
                info=translate("Delete File", "The file isn't there."),
            )
            return

        settings = Settings()
        in_slideshow = bool(getattr(self._ctx, "is_slideshow_mode", False))
        is_permanent = (
            False
            if in_slideshow
            else settings.get("player/delete_mode") == DeleteMode.PERMANENT
        )

        if (in_slideshow or settings.get("player/ask_before_delete")) and (
            not self._is_confirmed(path, is_permanent)
        ):
            return

        cells = self._cells_of(path)

        for cell in cells:
            cell.release_player()

        def deleted(is_gone: bool) -> None:
            self._is_deleting = False

            if is_gone:
                self._go_on_from(path)
                return

            # those still there: closed meanwhile, or not
            for cell in cells:
                if not sip.isdeleted(cell):
                    cell.reload()

        self._is_deleting = True
        self._delete(path, is_permanent, deleted)

    def _delete_cached_stream(self, block, cache_dir: Path) -> None:
        title = getattr(block, "title", None) or cache_dir.name
        confirmed = QCustomMessageBox.confirm(
            self.parent(),
            translate("Delete File", "Delete Video"),
            translate("Delete File", "Delete {NAME}?").format(NAME=title),
            translate("Delete File", "Delete"),
            info=_goes_to_trash_txt(),
        )
        if not confirmed:
            return

        block.release_player()

        def _done(is_gone: bool) -> None:
            self._is_deleting = False
            if is_gone:
                if not sip.isdeleted(block):
                    block.navigation.go_on_from_deleted()
                return
            QCustomMessageBox.critical(
                self.parent(),
                translate("Delete File", "Delete Video"),
                _not_moved_txt(title),
            )
            if not sip.isdeleted(block):
                block.reload()

        self._is_deleting = True
        self._trash_with_retry(cache_dir, _done)

    def _cells_of(self, path: Path) -> list:
        """The cells with the file open: as their own, or as the file a
        .strm file of theirs links to."""

        key = file_key(path)

        return [
            block
            for block in self._ctx.video_blocks
            if block.video_params is not None
            and key
            in {
                file_key(uri)
                for uri in (block.video_params.uri, block.played_uri)
                if isinstance(uri, Path)
            }
        ]

    def _go_on_from(self, path: Path):
        """The file is gone: off every list it was on, for reading the list
        again not to put it back, and every cell that had it open on to its
        next video."""

        key = file_key(path)
        lists = self._ctx.lists

        for media_list in lists.lists():
            # a channel list's links passed over without a look
            gone = [
                item
                for item in media_list.items
                if isinstance(item.uri, Path) and file_key(item.uri) == key
            ]

            if not gone:
                continue

            gone_keys = {item.key for item in gone}
            kept = tuple(item for item in media_list.items if item.key not in gone_keys)

            lists.put(with_removed(media_list, gone).model_copy(update={"items": kept}))

        for cell in self._cells_of(path):
            cell.navigation.go_on_from_deleted()

    def _is_there(self, path: Path) -> bool:
        try:
            return path.exists()
        except OSError:
            return False

    def _is_confirmed(self, path: Path, is_permanent: bool) -> bool:
        title = translate("Delete File", "Delete File")

        if is_permanent:
            return QCustomMessageBox.confirm(
                self.parent(),
                title,
                #: NAME is the file's name, as "film.mp4"
                translate("Delete File", "Delete {NAME} permanently?").format(
                    NAME=path.name
                ),
                translate("Delete File", "Delete Permanently"),
                info=_cant_undo_txt(),
                is_destructive=True,
                icon=QMessageBox.Icon.Warning,
            )

        return QCustomMessageBox.confirm(
            self.parent(),
            title,
            #: NAME is the file's name, as "film.mp4"
            translate("Delete File", "Delete {NAME}?").format(NAME=path.name),
            translate("Delete File", "Delete"),
            info=_goes_to_trash_txt(),
        )

    def _delete(
        self, path: Path, is_permanent: bool, done: Callable[[bool], None]
    ) -> None:
        """The file deleted, and done told whether it is gone: to the
        Trash, or permanently, where the settings say so, or there could
        be no Trash and the viewer says so."""

        if is_permanent:
            done(self._delete_permanently(path))
            return

        def trashed(is_moved: bool) -> None:
            if is_moved:
                done(True)
            elif not self._is_permanent_confirmed(path):
                done(False)
            else:
                done(self._delete_permanently(path))

        self._trash_with_retry(path, trashed)

    def _trash_with_retry(
        self,
        target: Path,
        done: Callable[[bool], None],
        *,
        attempt: int = 1,
    ) -> None:
        """Move `target` to the Recycle Bin, retrying briefly while async mpv
        teardown finishes releasing the file handle on Windows."""

        if not self._is_there(target):
            done(True)
            return

        def _on_attempt(is_moved: bool) -> None:
            if is_moved or not self._is_there(target):
                done(True)
                return

            if env.IS_WINDOWS and attempt < _TRASH_MAX_ATTEMPTS:
                QTimer.singleShot(
                    _TRASH_RETRY_INTERVAL_MS,
                    lambda: self._trash_with_retry(target, done, attempt=attempt + 1),
                )
                return

            done(False)

        move_to_trash(target, _on_attempt)

    def _is_permanent_confirmed(self, path: Path) -> bool:
        return QCustomMessageBox.confirm(
            self.parent(),
            translate("Delete File", "Delete File"),
            _not_moved_txt(path.name),
            translate("Delete File", "Delete Permanently"),
            info=translate(
                "Delete File", "Delete it permanently? This can't be undone."
            ),
            is_destructive=True,
            icon=QMessageBox.Icon.Warning,
        )

    def _delete_permanently(self, path: Path) -> bool:
        try:
            path.unlink()
        except FileNotFoundError:
            return True
        except OSError as e:
            QCustomMessageBox.critical(
                self.parent(),
                translate("Delete File", "Delete File"),
                _not_deleted_txt(path.name),
                info=e.strerror or str(e),
            )
            return False

        return True


def _not_deleted_txt(name: str) -> str:
    #: NAME is the file's name, as "film.mp4"
    return translate("Delete File", "Couldn't delete {NAME}").format(NAME=name)


def _cant_undo_txt() -> str:
    return translate("Delete File", "This can't be undone.")


def _goes_to_trash_txt() -> str:
    if env.IS_WINDOWS:
        #: Windows only
        return translate("Delete File", "It goes to the Recycle Bin.")

    #: macOS and Linux only
    return translate("Delete File", "It goes to the Trash.")


def _not_moved_txt(name: str) -> str:
    if env.IS_WINDOWS:
        #: Windows only; NAME is the file's name, as "film.mp4"
        text = translate("Delete File", "Couldn't move {NAME} to the Recycle Bin")
    else:
        #: macOS and Linux only; NAME is the file's name, as "film.mp4"
        text = translate("Delete File", "Couldn't move {NAME} to the Trash")

    return text.format(NAME=name)
