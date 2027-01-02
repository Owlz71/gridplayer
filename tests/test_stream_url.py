"""Video stream URL detection and automatic clipboard playback."""

from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QMimeData, QObject, QUrl, pyqtSignal
from PyQt6.QtTest import QTest

from gridplayer.player.managers import clipboard_watch as cw_module
from gridplayer.player.managers.clipboard_watch import ClipboardWatchManager
from gridplayer.utils.stream_url import (
    extract_video_stream_urls,
    is_video_stream_url,
)
from tests.conftest import FakeSettings


class TestVideoStreamUrlDetection:
    @pytest.mark.parametrize(
        "url",
        [
            "https://vdownload.hembed.com/409517-1080p.mp4?secure=FJsgirdsbsxFB07Mqr41EQ==,1796173259",
            '"https://vdownload.hembed.com/409517-1080p.mp4?secure=abc"',
            "<https://cdn.example.com/clip.mp4>",
            "https://cdn.example.com/409517-1080p.mp4,1796173259",
            "https://cdn.example.com/video/movie.MP4",
            "http://example.com/live/stream.m3u8?token=abc",
            "https://example.com/dash/manifest.mpd",
            "https://example.com/clips/demo.webm#t=10",
            "https://example.com/encoded/my%20clip.mkv?dl=1",
            "https://example.com/download?file=sample.mp4&sig=123",
            "https://example.com/play?format=m3u8&id=42",
            "https://example.com/media?mime=video/mp4",
            "rtsp://192.168.1.10:554/stream1",
            "rtmp://live.example.com/app/key",
        ],
    )
    def test_recognizes_video_stream_urls(self, url):
        assert is_video_stream_url(url)

    @pytest.mark.parametrize(
        "text",
        [
            "",
            "hello world",
            "https://example.com/page.html",
            "https://github.com/vzhd1701/gridplayer",
            "https://example.com/image.png",
            "https://example.com/video.mp4 extra words",
            "ftp://example.com/video.mp4",
            "/local/path/video.mp4",
        ],
    )
    def test_rejects_non_video_stream_text(self, text):
        assert not is_video_stream_url(text)

    def test_extracts_multiple_deduplicated_stream_urls(self):
        url1 = "https://vdownload.hembed.com/409517-1080p.mp4?secure=abc,123"
        url2 = "https://cdn.example.com/index.m3u8"
        text = f'  "{url1}"\n\n{url2}\n{url1}\n'

        assert extract_video_stream_urls(text) == [url1, url2]

    def test_ignores_mixed_prose_containing_a_video_url(self):
        text = "Watch this clip:\nhttps://example.com/video.mp4\npretty cool"

        assert extract_video_stream_urls(text) == []


class _FakeClipboard(QObject):
    dataChanged = pyqtSignal()

    def __init__(self, initial: str = ""):
        super().__init__()
        self._text = initial
        self._owned = False
        self._mime = QMimeData()
        self.seq = 1
        self.empty_reads_left = 0

    def text(self) -> str:
        if self.empty_reads_left > 0:
            self.empty_reads_left -= 1
            return ""
        return self._text

    def mimeData(self) -> QMimeData:
        return self._mime

    def ownsClipboard(self) -> bool:
        return self._owned

    def simulate_copy(
        self,
        text: str,
        *,
        owned: bool = False,
        emit_signal: bool = True,
        bump_seq: bool = True,
        urls: list[str] | None = None,
    ) -> None:
        self._text = text
        self._owned = owned
        self._mime = QMimeData()
        if urls:
            self._mime.setUrls([QUrl(u) for u in urls])
        if bump_seq:
            self.seq += 1
        if emit_signal:
            self.dataChanged.emit()


class TestClipboardWatchManager:
    @pytest.fixture
    def env(self, monkeypatch):
        clipboard = _FakeClipboard(initial="https://example.com/preexisting.mp4")
        added: list[list[str]] = []
        values = {"streaming/clipboard_watch": True}

        monkeypatch.setattr(cw_module, "Settings", lambda: FakeSettings(values))
        monkeypatch.setattr(cw_module, "is_modal_open", lambda: False)
        monkeypatch.setattr(cw_module, "_READ_DELAY_MS", 5)
        monkeypatch.setattr(cw_module, "_RETRY_DELAY_MS", 5)
        monkeypatch.setattr(cw_module, "_POLL_INTERVAL_MS", 20)
        monkeypatch.setattr(
            cw_module, "_clipboard_sequence_number", lambda: clipboard.seq
        )
        monkeypatch.setattr(
            cw_module.QApplication, "clipboard", staticmethod(lambda: clipboard)
        )

        ctx = SimpleNamespace(
            commands=SimpleNamespace(
                add_media=added.append,
                add_media_at_start=added.append,
            )
        )
        manager = ClipboardWatchManager(context=ctx)
        manager.init()

        yield SimpleNamespace(
            manager=manager,
            clipboard=clipboard,
            added=added,
            values=values,
        )

        manager.cleanup()

    def test_initial_clipboard_is_not_auto_played(self, env):
        QTest.qWait(50)
        assert env.added == []

    def test_copies_of_video_stream_urls_open_in_new_cell(self, env):
        url = "https://vdownload.hembed.com/409517-1080p.mp4?secure=FJsgirdsbsxFB07Mqr41EQ==,1796173259"

        env.clipboard.simulate_copy(url)
        QTest.qWait(40)

        assert env.added == [[url]]

        # Duplicate signal with same sequence number does not add a second cell
        env.clipboard.simulate_copy(url, bump_seq=False)
        QTest.qWait(40)
        assert env.added == [[url]]

        # Explicit second copy of the same URL bumps sequence and opens a new cell
        env.clipboard.simulate_copy(url, bump_seq=True)
        QTest.qWait(40)
        assert env.added == [[url], [url]]

    def test_retries_when_windows_clipboard_is_temporarily_locked(self, env):
        url = "https://cdn.example.com/locked.mp4?token=1"
        env.clipboard.empty_reads_left = 2

        env.clipboard.simulate_copy(url)
        QTest.qWait(60)

        assert env.added == [[url]]

    def test_polling_detects_copy_even_without_data_changed_signal(self, env):
        url = "https://cdn.example.com/background-copy.m3u8"

        env.clipboard.simulate_copy(url, emit_signal=False)
        QTest.qWait(70)

        assert env.added == [[url]]

    def test_falls_back_to_mime_urls_when_text_is_empty(self, env):
        url = "https://cdn.example.com/from-mime.mp4"

        env.clipboard.simulate_copy("", urls=[url])
        QTest.qWait(40)

        assert env.added == [[url]]

    def test_auto_adds_copied_local_video_files_and_ignores_others(self, env, tmp_path):
        vid = tmp_path / "telegram_clip.mp4"
        vid.write_bytes(b"mp4-data")
        txt = tmp_path / "notes.txt"
        txt.write_text("hi", encoding="utf-8")

        env.clipboard.simulate_copy(
            "",
            urls=[
                QUrl.fromLocalFile(str(vid)).toString(),
                QUrl.fromLocalFile(str(txt)).toString(),
            ],
        )
        QTest.qWait(40)

        assert env.added == [[str(vid)]]

    def test_ignores_own_clipboard_copies(self, env):
        env.clipboard.simulate_copy(
            "https://example.com/copied-from-app.mp4", owned=True
        )
        QTest.qWait(40)

        assert env.added == []

    def test_ignores_non_video_urls(self, env):
        env.clipboard.simulate_copy("https://example.com/article")
        QTest.qWait(40)

        assert env.added == []

    def test_respects_modal_dialog_and_enabled_toggle(self, env, monkeypatch):
        monkeypatch.setattr(cw_module, "is_modal_open", lambda: True)
        env.clipboard.simulate_copy("https://example.com/while-modal.mp4")
        QTest.qWait(40)
        assert env.added == []

        monkeypatch.setattr(cw_module, "is_modal_open", lambda: False)
        env.manager.set_enabled(False)
        env.clipboard.simulate_copy("https://example.com/while-disabled.mp4")
        QTest.qWait(40)
        assert env.added == []

        # Re-enabling snapshots current clipboard so disabled-era link doesn't fire
        env.manager.set_enabled(True)
        QTest.qWait(40)
        assert env.added == []

        env.clipboard.simulate_copy("https://example.com/after-reenable.mp4")
        QTest.qWait(40)
        assert env.added == [["https://example.com/after-reenable.mp4"]]

    def test_cleanup_disconnects_clipboard(self, env):
        env.manager.cleanup()
        env.clipboard.simulate_copy("https://example.com/after-close.mp4")
        QTest.qWait(40)

        assert env.added == []
