"""The few seconds' Undo shown over the player after a change that comes
without a question: a video replaced by a drop, videos added from the
clipboard."""

from __future__ import annotations

import logging
from collections.abc import Callable

from gridplayer.player.managers.base import ManagerBase
from gridplayer.widgets.undo_toast import UndoToast

_log = logging.getLogger(__name__)


class UndoToastManager(ManagerBase):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        self._toast: UndoToast | None = None
        self._undo: Callable[[], None] | None = None

    def offer(self, text: str, undo: Callable[[], None]) -> None:
        """A change that can be taken back for a few seconds: a newer one
        replaces the one before it, which can no longer be."""

        if self._toast is None:
            self._toast = UndoToast(self.parent())
            self._toast.undo_clicked.connect(self._take_back)
            self._toast.expired.connect(self._forget)

        self._undo = undo
        self._toast.offer(text)

    def dismiss(self) -> None:
        self._undo = None

        if self._toast is not None:
            self._toast.dismiss()

    def cleanup(self) -> None:
        self.dismiss()

        if self._toast is not None:
            self._toast.deleteLater()
            self._toast = None

    def _forget(self) -> None:
        self._undo = None

    def _take_back(self) -> None:
        undo, self._undo = self._undo, None

        if undo is None:
            return

        try:
            undo()
        except Exception:
            _log.exception("Taking the change back failed")
