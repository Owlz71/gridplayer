"""Watch the system clipboard and open copied video stream URLs in new cells."""

from __future__ import annotations

import contextlib
import ctypes
import sys
from pathlib import Path

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

from gridplayer.params.extensions import SUPPORTED_VIDEO_EXT
from gridplayer.player.managers.base import ManagerBase
from gridplayer.settings import Settings
from gridplayer.utils.qt import is_modal_open
from gridplayer.utils.stream_url import extract_video_stream_urls

_VIDEO_SUFFIXES = frozenset(f".{ext.lower()}" for ext in SUPPORTED_VIDEO_EXT)

# Defer reading briefly after a clipboard update: on Windows the copying app
# (or Clipboard History) may still hold OpenClipboard for tens of milliseconds.
_READ_DELAY_MS = 80
_RETRY_DELAY_MS = 100
_MAX_READ_RETRIES = 3

# Lightweight Windows sequence-number poll so unfocused/background windows
# never miss clipboard changes if Qt's dataChanged signal does not fire.
_POLL_INTERVAL_MS = 350


def _clipboard_sequence_number() -> int | None:
    """Monotonic Windows clipboard sequence counter, or None on other OSes."""

    if sys.platform != "win32":
        return None

    try:
        return int(ctypes.windll.user32.GetClipboardSequenceNumber())
    except (AttributeError, OSError):
        return None


def _read_clipboard_media(clipboard) -> tuple[str, list[str]]:
    """Read clipboard text and any copied local video file paths (e.g. from Telegram)."""

    local_videos: list[str] = []
    seen_files: set[str] = set()
    mime = clipboard.mimeData()
    if mime is not None and mime.hasUrls():
        for url in mime.urls():
            if not url.isLocalFile():
                continue
            local_path = url.toLocalFile()
            if not local_path:
                continue
            path = Path(local_path)
            if path.suffix.lower() not in _VIDEO_SUFFIXES or not path.is_file():
                continue
            norm = str(path)
            if norm not in seen_files:
                seen_files.add(norm)
                local_videos.append(norm)

    if local_videos:
        return "", local_videos

    return _read_clipboard_text(clipboard), []


def _read_clipboard_text(clipboard) -> str:
    """Read clipboard text, falling back to URL MIME entries when text is empty."""

    text = clipboard.text()
    if text and text.strip():
        return text

    mime = clipboard.mimeData()
    if mime is not None and mime.hasUrls():
        urls = [
            url.url()
            for url in mime.urls()
            if not url.isLocalFile() and url.url().strip()
        ]
        if urls:
            return "\n".join(urls)

    return ""


class ClipboardWatchManager(ManagerBase):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        self._is_enabled = bool(Settings().get("streaming/clipboard_watch"))
        self._last_seen_text: str | None = None
        self._last_seq: int | None = None
        self._pending_seq: int | None = None
        self._read_retries = 0
        self._is_connected = False

        self._read_timer = QTimer(self)
        self._read_timer.setSingleShot(True)
        self._read_timer.timeout.connect(self._process_clipboard)

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(_POLL_INTERVAL_MS)
        self._poll_timer.timeout.connect(self._poll_clipboard)

    def init(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is None:
            return

        # Ignore whatever was already on the clipboard before GridPlayer opened
        self._snapshot_clipboard(clipboard)
        clipboard.dataChanged.connect(self._on_clipboard_changed)
        self._is_connected = True

        if self._is_enabled and _clipboard_sequence_number() is not None:
            self._poll_timer.start()

    def set_enabled(self, is_enabled: bool) -> None:
        self._is_enabled = bool(is_enabled)
        self._read_timer.stop()

        if self._is_enabled:
            # Snapshot current clipboard when toggled on so old text doesn't fire
            clipboard = QApplication.clipboard()
            if clipboard is not None:
                self._snapshot_clipboard(clipboard)
            if self._is_connected and _clipboard_sequence_number() is not None:
                self._poll_timer.start()
        else:
            self._poll_timer.stop()

    def cleanup(self) -> None:
        self._read_timer.stop()
        self._poll_timer.stop()

        if not self._is_connected:
            return

        self._is_connected = False
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            with contextlib.suppress(RuntimeError, TypeError):
                clipboard.dataChanged.disconnect(self._on_clipboard_changed)

    def _snapshot_clipboard(self, clipboard) -> None:
        self._last_seq = _clipboard_sequence_number()
        self._pending_seq = None
        text, local_videos = _read_clipboard_media(clipboard)
        self._last_seen_text = "\n".join(local_videos) if local_videos else text

    def _poll_clipboard(self) -> None:
        if not self._is_enabled:
            return

        seq = _clipboard_sequence_number()
        if seq is None or seq == self._last_seq or seq == self._pending_seq:
            return

        self._schedule_read(seq)

    def _on_clipboard_changed(self) -> None:
        if not self._is_enabled:
            return

        seq = _clipboard_sequence_number()
        if seq is not None and (seq == self._last_seq or seq == self._pending_seq):
            return

        self._schedule_read(seq)

    def _schedule_read(self, seq: int | None) -> None:
        self._pending_seq = seq
        self._read_retries = 0
        self._read_timer.start(_READ_DELAY_MS)

    def _process_clipboard(self) -> None:
        if not self._is_enabled:
            self._pending_seq = None
            return

        seq = _clipboard_sequence_number()
        if seq is not None:
            self._pending_seq = seq

        if is_modal_open():
            if seq is not None:
                self._last_seq = seq
            self._pending_seq = None
            return

        clipboard = QApplication.clipboard()
        if clipboard is None or clipboard.ownsClipboard():
            if seq is not None:
                self._last_seq = seq
            self._pending_seq = None
            return

        text, local_videos = _read_clipboard_media(clipboard)
        if not text and not local_videos:
            if self._read_retries < _MAX_READ_RETRIES:
                self._read_retries += 1
                self._read_timer.start(_RETRY_DELAY_MS)
                return

            if seq is not None:
                self._last_seq = seq
            self._pending_seq = None
            return

        dedup_key = "\n".join(local_videos) if local_videos else text

        # On OSes without a sequence counter, deduplicate by content
        if seq is None and dedup_key == self._last_seen_text:
            self._pending_seq = None
            return

        if seq is not None:
            self._last_seq = seq
        self._pending_seq = None
        self._last_seen_text = dedup_key

        if local_videos:
            self._log.info(
                f"Auto-adding {len(local_videos)} local video file(s) from clipboard"
            )
            self._ctx.commands.add_media_at_start(local_videos)
            return

        urls = extract_video_stream_urls(text)
        if not urls:
            return

        self._log.info(f"Auto-adding {len(urls)} video stream URL(s) from clipboard")
        self._ctx.commands.add_media_at_start(urls)
