"""Local stream caching: settings, retention by last-played time, background
downloads across HTTP/DASH/HLS/split-audio streams, and zero-network replay."""

import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QEvent, QSettings, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget

from gridplayer.dialogs import settings as settings_dialog
from gridplayer.dialogs.settings import SettingsDialog
from gridplayer.models.chapter import Chapter
from gridplayer.models.grid_state import GridState
from gridplayer.models.stream import (
    HashableDict,
    Stream,
    StreamFragment,
    Streams,
    StreamSessionOpts,
)
from gridplayer.models.video import Video
from gridplayer.player.managers import settings as settings_manager
from gridplayer.settings import _default_settings, _Settings
from gridplayer.utils import cache, stream_cache
from gridplayer.widgets import video_block_stream
from gridplayer.widgets.video_block import VideoBlock
from gridplayer.widgets.video_block_chapters import ChapterControl
from gridplayer.widgets.video_block_status import StatusControl
from gridplayer.widgets.video_block_stream import StreamControl
from tests.conftest import FakeSettings, mock_block_parts


@pytest.fixture
def cache_cfg(tmp_path, monkeypatch):
    root = tmp_path / "stream-cache"
    values = {
        "streaming/cache_enabled": True,
        "streaming/cache_retention_days": 30,
        "streaming/cache_dir": "",
    }

    monkeypatch.setattr(stream_cache, "Settings", lambda: FakeSettings(values))
    monkeypatch.setattr(stream_cache, "default_stream_cache_dir", lambda: root)
    monkeypatch.setattr(stream_cache, "_last_pruned_at", time.monotonic())

    return root, values


def _write_entry(
    root: Path,
    url: str,
    *,
    video_bytes: bytes = b"video-data",
    video_name: str = "video.mp4",
    audio_bytes: bytes | None = None,
    audio_name: str = "audio.m4a",
    title: str = "Sample Video",
    chapters: list[dict] | None = None,
    age_days: float = 0.0,
) -> Path:
    entry_dir = root / stream_cache.cache_key(url)
    entry_dir.mkdir(parents=True, exist_ok=True)
    (entry_dir / video_name).write_bytes(video_bytes)

    audio_file = None
    if audio_bytes is not None:
        (entry_dir / audio_name).write_bytes(audio_bytes)
        audio_file = audio_name

    meta = {
        "version": stream_cache.META_VERSION,
        "url": url,
        "title": title,
        "video_file": video_name,
        "audio_file": audio_file,
        "audio_title": "English" if audio_file else "",
        "audio_language": "en" if audio_file else None,
        "is_audio_only": False,
        "duration_ms": 12000,
        "chapters": chapters or [],
        "downloaded_at": time.time() - age_days * stream_cache.SECONDS_PER_DAY,
        "last_played_at": time.time() - age_days * stream_cache.SECONDS_PER_DAY,
    }
    meta_path = entry_dir / stream_cache.META_FILENAME
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    if age_days:
        stamp = time.time() - age_days * stream_cache.SECONDS_PER_DAY
        os.utime(meta_path, (stamp, stamp))

    return entry_dir


def _wait_for_entry(url: str, timeout: float = 5.0) -> stream_cache.CachedStream | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        cached = stream_cache.lookup(url)
        if cached is not None:
            return cached
        time.sleep(0.02)
    return None


def _wait_idle(timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with stream_cache._lock:
            if not stream_cache._in_progress:
                return
        time.sleep(0.02)


class TestStableVideoId:
    """A site's page link and its short-lived media link are one video."""

    PAGE = "https://hanime1.me/watch?v=102264"
    CDN = "https://vdownload-3.hembed.com/102264-1080p.mp4?token=abc&expires=1"
    CDN_LATER = "https://vdownload-8.hembed.com/102264-1080p.mp4?token=xyz&expires=2"

    def test_the_page_and_every_media_link_share_a_key(self):
        sc_cdn = "https://vdownload.hembed.com/102264-sc-1080p.mp4?secure=abc,123"
        keys = {
            stream_cache.cache_key(u)
            for u in (self.PAGE, self.CDN, self.CDN_LATER, sc_cdn)
        }

        assert len(keys) == 1

    def test_other_videos_and_other_links_keep_their_own_keys(self):
        other = "https://hanime1.me/watch?v=102265"
        plain = "https://example.com/a.mp4"

        assert stream_cache.cache_key(other) != stream_cache.cache_key(self.PAGE)
        assert stream_cache.stable_id(plain) is None

    def test_a_copy_saved_under_a_media_link_is_found_by_the_page(self, cache_cfg):
        root, _ = cache_cfg
        legacy = root / "0123456789abcdef0123456789abcdef"
        legacy.mkdir(parents=True)
        (legacy / "video.mp4").write_bytes(b"video-data")
        (legacy / stream_cache.META_FILENAME).write_text(
            json.dumps({"url": self.CDN, "video_file": "video.mp4"}),
            encoding="utf-8",
        )

        cached = stream_cache.lookup(self.PAGE)

        assert cached is not None
        assert cached.video_path.name == "video.mp4"
        assert not legacy.exists()
        assert stream_cache.has_valid_entry(self.CDN_LATER)


class TestLookupAndRetention:
    def test_hit_returns_entry_and_refreshes_last_played(self, cache_cfg):
        root, _ = cache_cfg
        url = "https://example.com/clip.mp4"
        entry_dir = _write_entry(
            root,
            url,
            title="My Clip",
            chapters=[{"start_ms": 0, "name": "Intro"}],
            age_days=20,
        )
        meta_path = entry_dir / stream_cache.META_FILENAME
        old_mtime = meta_path.stat().st_mtime

        cached = stream_cache.lookup(url)

        assert cached is not None
        assert cached.video_path == (entry_dir / "video.mp4").resolve()
        assert cached.title == "My Clip"
        assert cached.chapters == (Chapter(start_ms=0, name="Intro"),)
        assert cached.duration_ms == 12000
        # Playing refreshed the last-played timestamp so it stays alive
        assert meta_path.stat().st_mtime > old_mtime

    def test_disabled_returns_none(self, cache_cfg):
        root, values = cache_cfg
        url = "https://example.com/clip.mp4"
        _write_entry(root, url)
        values["streaming/cache_enabled"] = False

        assert stream_cache.lookup(url) is None

    def test_expired_entry_deleted_on_lookup(self, cache_cfg):
        root, values = cache_cfg
        values["streaming/cache_retention_days"] = 30
        url = "https://example.com/old.mp4"
        entry_dir = _write_entry(root, url, age_days=31)

        assert stream_cache.lookup(url) is None
        assert not entry_dir.exists()

    def test_forever_retention_never_expires(self, cache_cfg):
        root, values = cache_cfg
        values["streaming/cache_retention_days"] = 0
        url = "https://example.com/ancient.mp4"
        _write_entry(root, url, age_days=500)

        assert stream_cache.lookup(url) is not None
        assert stream_cache.prune_expired() == 0

    def test_prune_removes_expired_and_keeps_recent(self, cache_cfg):
        root, values = cache_cfg
        values["streaming/cache_retention_days"] = 30
        old_dir = _write_entry(root, "https://example.com/old.mp4", age_days=45)
        fresh_dir = _write_entry(root, "https://example.com/fresh.mp4", age_days=5)
        orphan_dir = root / "abandoned-download"
        orphan_dir.mkdir(parents=True)
        (orphan_dir / "video.part").write_bytes(b"partial")

        removed = stream_cache.prune_expired(include_orphans=True)

        assert removed == 2
        assert not old_dir.exists()
        assert not orphan_dir.exists()
        assert fresh_dir.exists()

    def test_missing_audio_invalidates_entry(self, cache_cfg):
        root, _ = cache_cfg
        url = "https://example.com/split.mp4"
        entry_dir = _write_entry(root, url, audio_bytes=b"audio-data")
        (entry_dir / "audio.m4a").unlink()

        assert stream_cache.lookup(url) is None
        assert not entry_dir.exists()

    def test_general_cache_ignores_stream_cache_dir(self, tmp_path, monkeypatch):
        cache_dir = tmp_path / "app-cache"
        monkeypatch.setattr(cache, "cache_root", lambda: cache_dir)
        monkeypatch.setattr(cache, "_disk_bytes", None)

        stream_file = cache_dir / cache.STREAM_CACHE_DIR / "abc" / "video.mp4"
        stream_file.parent.mkdir(parents=True, exist_ok=True)
        stream_file.write_bytes(b"x" * 2048)

        assert cache.kept_bytes() == 0
        cache.clear()
        assert stream_file.exists()


class _FakeResponse:
    def __init__(
        self,
        *,
        url: str,
        body: bytes,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
    ):
        self.url = url
        self._body = body
        self.status_code = status_code
        self.headers = headers or {}

    @property
    def text(self) -> str:
        return self._body.decode("utf-8")

    def iter_content(self, chunk_size: int = 8192):
        for offset in range(0, len(self._body), chunk_size):
            yield self._body[offset : offset + chunk_size]

    def close(self) -> None:
        return None


class TestBackgroundDownloads:
    def _install_fake_http(
        self,
        monkeypatch,
        routes: dict[str, tuple[bytes, str]],
        *,
        override_content_length: dict[str, int] | None = None,
    ):
        hits: list[str] = []
        base_url = "https://cdn.example.test"

        def fake_get(url, headers=None, stream=False):
            path = url.removeprefix(base_url)
            hits.append(path)
            entry = routes.get(path)
            if entry is None:
                raise OSError(f"404 Not Found: {path}")

            payload, content_type = entry
            range_header = (headers or {}).get("Range")
            if range_header and range_header.startswith("bytes="):
                start_s, end_s = range_header.removeprefix("bytes=").split("-", 1)
                start = int(start_s)
                end = min(int(end_s) if end_s else len(payload) - 1, len(payload) - 1)
                chunk = payload[start : end + 1]
                return _FakeResponse(
                    url=url,
                    body=chunk,
                    status_code=206,
                    headers={
                        "Content-Type": content_type,
                        "Content-Range": f"bytes {start}-{end}/{len(payload)}",
                        "Content-Length": str(len(chunk)),
                    },
                )

            reported_len = (
                override_content_length.get(path, len(payload))
                if override_content_length
                else len(payload)
            )
            return _FakeResponse(
                url=url,
                body=payload,
                status_code=200,
                headers={
                    "Content-Type": content_type,
                    "Content-Length": str(reported_len),
                },
            )

        fake_session = SimpleNamespace(http=SimpleNamespace(get=fake_get))
        monkeypatch.setattr(
            stream_cache, "_build_session", lambda stream, headers: fake_session
        )
        return base_url, hits

    def test_http_direct_download_and_zero_traffic_replay(self, cache_cfg, monkeypatch):
        payload = b"MP4-FAKE-PAYLOAD" * 256
        base_url, hits = self._install_fake_http(
            monkeypatch, {"/movie.mp4": (payload, "video/mp4")}
        )
        url = f"{base_url}/movie.mp4"

        queued = stream_cache.enqueue_download(
            url=url,
            stream=Stream(url=url, protocol="direct"),
            title="Movie",
        )
        assert queued

        cached = _wait_for_entry(url)
        assert cached is not None
        assert cached.video_path.read_bytes() == payload
        assert cached.video_path.suffix == ".mp4"
        assert cached.title == "Movie"
        assert hits == ["/movie.mp4"]

        # Subsequent lookup does zero network traffic
        hits.clear()
        again = stream_cache.lookup(url)
        assert again is not None
        assert again.video_path == cached.video_path
        assert hits == []

    def test_truncated_download_is_not_committed(self, cache_cfg, monkeypatch):
        base_url, _ = self._install_fake_http(
            monkeypatch,
            {"/partial.mp4": (b"short", "video/mp4")},
            override_content_length={"/partial.mp4": 10000},
        )
        url = f"{base_url}/partial.mp4"

        assert stream_cache.enqueue_download(
            url=url, stream=Stream(url=url, protocol="direct")
        )
        _wait_idle()

        assert stream_cache.lookup(url) is None

    def test_http_piece_size_download(self, cache_cfg, monkeypatch):
        payload = bytes(range(256)) * 20  # 5120 bytes
        base_url, hits = self._install_fake_http(
            monkeypatch, {"/video": (payload, "video/webm")}
        )
        url = f"{base_url}/video"

        stream = Stream(
            url=url,
            protocol="http",
            piece_size=1024,
            session=StreamSessionOpts(service="test", session_headers=HashableDict()),
        )
        assert stream_cache.enqueue_download(url=url, stream=stream)

        cached = _wait_for_entry(url)
        assert cached is not None
        assert cached.video_path.read_bytes() == payload
        assert cached.video_path.suffix == ".webm"
        assert len(hits) == 5

    def test_split_video_and_audio_download(self, cache_cfg, monkeypatch):
        video_bytes = b"VIDEO-BYTES" * 100
        audio_bytes = b"AUDIO-BYTES" * 100
        base_url, _ = self._install_fake_http(
            monkeypatch,
            {
                "/v.mp4": (video_bytes, "video/mp4"),
                "/a.m4a": (audio_bytes, "audio/mp4"),
            },
        )
        page_url = "https://example.com/watch?v=123"
        stream = Stream(
            url=f"{base_url}/v.mp4",
            protocol="http_hls",
            audio_tracks=Streams(
                {
                    "English": Stream(
                        url=f"{base_url}/a.m4a",
                        protocol="http_hls",
                        is_audio_only=True,
                        language="en",
                    )
                }
            ),
        )

        assert stream_cache.enqueue_download(url=page_url, stream=stream, title="Split")

        cached = _wait_for_entry(page_url)
        assert cached is not None
        assert cached.video_path.read_bytes() == video_bytes
        assert cached.audio_path is not None
        assert cached.audio_path.read_bytes() == audio_bytes
        assert cached.stream_audio is not None
        assert cached.stream_audio.title == "English"
        assert cached.stream_audio.language == "en"

    def test_dash_vod_fragments_download(self, cache_cfg, monkeypatch):
        init_bytes = b"INIT"
        seg1 = b"SEG1-DATA"
        seg2 = b"SEG2-DATA"
        base_url, _ = self._install_fake_http(
            monkeypatch,
            {
                "/init.mp4": (init_bytes, "video/mp4"),
                "/seg1.m4s": (seg1, "video/mp4"),
                "/seg2.m4s": (seg2, "video/mp4"),
            },
        )
        page_url = "https://example.com/dash-vod"
        stream = Stream(
            url=f"{base_url}/manifest.mpd",
            protocol="dash",
            init_fragment=StreamFragment(url=f"{base_url}/init.mp4"),
            fragments=(
                StreamFragment(url=f"{base_url}/seg1.m4s", duration=2.0),
                StreamFragment(url=f"{base_url}/seg2.m4s", duration=2.0),
            ),
        )

        assert stream_cache.enqueue_download(url=page_url, stream=stream)

        cached = _wait_for_entry(page_url)
        assert cached is not None
        assert cached.video_path.read_bytes() == init_bytes + seg1 + seg2

    def test_hls_vod_download_and_live_hls_skipped(self, cache_cfg, monkeypatch):
        vod_m3u8 = (
            b"#EXTM3U\n"
            b"#EXT-X-TARGETDURATION:4\n"
            b"#EXTINF:4.0,\n"
            b"seg1.ts\n"
            b"#EXTINF:4.0,\n"
            b"seg2.ts\n"
            b"#EXT-X-ENDLIST\n"
        )
        live_m3u8 = b"#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4.0,\nseg1.ts\n"
        base_url, _ = self._install_fake_http(
            monkeypatch,
            {
                "/vod.m3u8": (vod_m3u8, "application/vnd.apple.mpegurl"),
                "/live.m3u8": (live_m3u8, "application/vnd.apple.mpegurl"),
                "/seg1.ts": (b"TS1", "video/mp2t"),
                "/seg2.ts": (b"TS2", "video/mp2t"),
            },
        )

        vod_url = f"{base_url}/vod.m3u8"
        assert stream_cache.enqueue_download(
            url=vod_url, stream=Stream(url=vod_url, protocol="hls_proxy")
        )
        cached = _wait_for_entry(vod_url)
        assert cached is not None
        assert cached.video_path.read_bytes() == b"TS1TS2"
        assert cached.video_path.suffix == ".ts"

        live_url = f"{base_url}/live.m3u8"
        assert stream_cache.enqueue_download(
            url=live_url, stream=Stream(url=live_url, protocol="hls_proxy")
        )
        _wait_idle()
        assert stream_cache.lookup(live_url) is None

    def test_live_dash_protocol_rejected(self, cache_cfg):
        assert not stream_cache.enqueue_download(
            url="https://example.com/live",
            stream=Stream(url="https://example.com/live.mpd", protocol="dash_live"),
        )
        assert not stream_cache.enqueue_download(
            url="https://example.com/live2",
            stream=Stream(url="https://example.com/live.mpd", protocol="dash_proxy"),
        )


class TestVideoBlockIntegration:
    def _make_block(self, url: str, monkeypatch):
        monkeypatch.setattr(video_block_stream, "QTimer", lambda parent=None: Mock())
        block = Mock(spec=VideoBlock)
        mock_block_parts(block)
        block._ctx = SimpleNamespace(
            lists=Mock(is_waiting=Mock(return_value=False)),
            commands=Mock(add_stream=Mock(return_value="http://127.0.0.1:9999/?s=1")),
        )
        block.video_params = Video(uri=url)
        block.is_resolved_first = True
        block.is_live = False
        block._default_title = None
        block._custom_title = None
        block.title = None
        block._played_uri = None
        block._item_headers = {}
        block.size_tuple = (640, 360)
        block.list_aspect_ratio = ""
        block.list_crop_ratio = ""
        block.site_length_ms = 0
        block.url_resolver = Mock()
        block.load_video = Mock()
        block.status = StatusControl(block)
        block.status.load_stage = None
        block.status.load_steps = ()
        block.status.show_resolving_link = Mock()
        block.status.show_opening = Mock()
        block.chapters = ChapterControl(block)
        block.stream = StreamControl(block)
        block.navigation.is_list_file_gone = False
        block.recovery.retries = 0
        block.audio.selected_slave_uri = None
        block.subtitles.selected_slave_uris = ()
        block.view.fill_limit = 100
        block._open = lambda uri, **kw: VideoBlock._open(block, uri, **kw)
        block._open_cached = lambda cached: VideoBlock._open_cached(block, cached)
        return block

    def test_cache_hit_skips_resolver_and_opens_local_file(
        self, cache_cfg, monkeypatch
    ):
        root, _ = cache_cfg
        url = "https://example.com/cached.mp4"
        entry_dir = _write_entry(
            root,
            url,
            title="Cached Title",
            audio_bytes=b"audio-bytes",
        )
        block = self._make_block(url, monkeypatch)

        VideoBlock._start_load(block)

        block.url_resolver.resolve.assert_not_called()
        assert block.video_params.uri == url
        assert block._played_uri == (entry_dir / "video.mp4").resolve()
        assert block.title == "Cached Title"

        media_input = block.load_video.emit.call_args[0][0]
        assert media_input.uri == str((entry_dir / "video.mp4").resolve())
        assert media_input.stream_audio is not None
        assert media_input.stream_audio.uri == str((entry_dir / "audio.m4a").resolve())

    def test_manual_download_only_and_skips_live(self, cache_cfg, monkeypatch, mocker):
        enqueue = mocker.patch.object(
            stream_cache, "enqueue_download", return_value=True
        )
        url = "https://example.com/vod.mp4"
        block = self._make_block(url, monkeypatch)
        block.played_uri = url
        block._default_title = "My VOD"
        block.site_length_ms = 5000
        block.chapters.set_site_chapters((Chapter(start_ms=0, name="Start"),))

        stream = Stream(url=url, protocol="direct")
        block.stream._cache_candidate = (
            url,
            stream,
            {"Referer": "https://example.com"},
        )
        block.is_live = True
        block.stream.maybe_cache_current()
        assert not block.stream.can_download
        assert not block.stream.download_current()
        enqueue.assert_not_called()

        block.stream._cache_candidate = (
            url,
            stream,
            {"Referer": "https://example.com"},
        )
        block.is_live = False
        # Playback alone must NOT auto-download
        block.stream.maybe_cache_current()
        enqueue.assert_not_called()
        assert block.stream.can_download
        assert block.stream.download_state() == "idle"

        # Manual trigger (button click or E key) enqueues with force=True
        assert block.stream.download_current() is True
        enqueue.assert_called_once()
        kwargs = enqueue.call_args.kwargs
        assert kwargs["url"] == url
        assert kwargs["stream"] == stream
        assert kwargs["headers"] == {"Referer": "https://example.com"}
        assert kwargs["title"] == "My VOD"
        assert kwargs["chapters"] == (Chapter(start_ms=0, name="Start"),)
        assert kwargs["duration_ms"] == 5000
        assert kwargs["force"] is True
        assert callable(kwargs["on_done"])

    def test_auto_download_after_two_loops(self, mocker, monkeypatch):
        from gridplayer.models.video import Video
        from gridplayer.widgets.video_block import VideoBlock
        from gridplayer.widgets.video_block_stream import StreamControl

        enqueue = mocker.patch.object(
            stream_cache, "enqueue_download", return_value=True
        )
        mocker.patch.object(stream_cache, "is_downloading", return_value=False)
        mocker.patch.object(stream_cache, "has_valid_entry", return_value=False)

        cache_enabled = [True]
        fake_settings = Mock()
        fake_settings.get.side_effect = lambda key: (
            cache_enabled[0] if key == "streaming/cache_enabled" else None
        )
        monkeypatch.setattr(
            "gridplayer.widgets.video_block_stream.Settings",
            lambda: fake_settings,
        )

        block = Mock(spec=VideoBlock)
        block.is_live = False
        block.is_closing = False
        block._default_title = "Loop VOD"
        block.site_length_ms = 8000
        block.chapters = Mock(site_chapters=())
        block.info_change = Mock()
        block.download_state_change = Mock()
        block.video_params = Video(uri="https://example.com/loop.mp4")

        mocker.patch("gridplayer.widgets.video_block_stream.QTimer")
        ctrl = StreamControl(block)
        url = "https://example.com/loop.mp4"
        stream = Stream(url=url, protocol="direct")
        ctrl._cache_candidate = (url, stream, {})

        # Loop 1 -> should not download yet
        assert ctrl.note_loop_completed() is False
        enqueue.assert_not_called()

        # Loop 2 -> automatically triggers local download
        assert ctrl.note_loop_completed() is True
        enqueue.assert_called_once()
        assert enqueue.call_args.kwargs["url"] == url

        # Loop 3 -> does not trigger again for the same playback
        assert ctrl.note_loop_completed() is False
        enqueue.assert_called_once()

        # Resetting candidate resets loop count; disabled cache skips auto-download
        ctrl.forget_cache_candidate()
        ctrl._cache_candidate = (url, stream, {})
        cache_enabled[0] = False
        assert ctrl.note_loop_completed() is False
        assert ctrl.note_loop_completed() is False
        enqueue.assert_called_once()

        # Plain loop wrap on VideoBlock delegates to stream.note_loop_completed
        block.stream = ctrl
        cache_enabled[0] = True
        ctrl.forget_cache_candidate()
        ctrl._cache_candidate = (url, stream, {})
        VideoBlock._loop_wrapped(block)
        enqueue.assert_called_once()
        VideoBlock._loop_wrapped(block)
        assert enqueue.call_count == 2

    def test_overlay_download_button_size_and_placement(self):
        from gridplayer.widgets.video_overlay import OverlayBlock

        overlay = OverlayBlock()
        overlay.resize(640, 360)
        overlay.show()
        overlay.set_position(1000, 100_000)
        overlay.set_download_state("idle")
        overlay.lay_out_now()

        try:
            btn = overlay.download_button
            vol_btn = overlay.volume_button
            bar = overlay.progress_bar

            assert not btn.isHidden()
            # 3x standard button size
            assert btn.width() == vol_btn.width() * 3
            assert btn.height() == vol_btn.height() * 3
            # Hidden visually until hovered, while keeping its hitbox placed
            assert not btn.is_revealed()
            assert overlay.volume_bar.isHidden()
            # Above progress bar and volume button, immediately left of volume
            assert btn.geometry().bottom() < bar.geometry().top()
            assert btn.geometry().bottom() < vol_btn.geometry().top()
            assert btn.geometry().right() < vol_btn.geometry().left()
            # Hovering volume reveals volume bar cleanly to the right of download
            overlay._set_volume_hovered(True)
            overlay.lay_out_now()
            assert not overlay.volume_bar.isHidden()
            assert btn.geometry().right() < overlay.volume_bar.geometry().left()
        finally:
            overlay.close()


class TestStreamCacheSettingsDialog:
    @pytest.fixture
    def dialog_settings(self, tmp_path, monkeypatch):
        store = _Settings.__new__(_Settings)
        store.settings = QSettings(
            str(tmp_path / "settings.ini"), QSettings.Format.IniFormat
        )
        monkeypatch.setattr(settings_dialog, "Settings", lambda: store)
        monkeypatch.setattr(stream_cache, "Settings", lambda: store)
        return store

    @pytest.fixture
    def stream_cache_root(self, _no_real_stream_cache):
        return _no_real_stream_cache

    @pytest.fixture
    def make_dialog(self, dialog_settings, stream_cache_root):
        made = []

        def _make():
            dialog = SettingsDialog(None)
            made.append(dialog)
            return dialog

        yield _make

        for dialog in made:
            dialog.close()
            dialog.deleteLater()

        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def _said(self, dialog, text, timeout=5):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            QTest.qWait(10)
            if dialog.streamCacheSize.text() == text:
                return True
        return False

    def test_defaults_and_enable_controls(self, make_dialog, dialog_settings):
        dialog = make_dialog()

        assert dialog.widget("streaming/cache_enabled").isChecked()
        assert dialog.widget("streaming/cache_retention_days").value() == 30
        assert dialog.widget("streaming/cache_retention_days").isEnabled()
        assert dialog.widget("streaming/cache_dir").isEnabled()

        dialog.widget("streaming/cache_enabled").setChecked(False)
        assert not dialog.widget("streaming/cache_retention_days").isEnabled()
        # Folder stays editable for manual downloads
        assert dialog.widget("streaming/cache_dir").isEnabled()

        dialog.widget("streaming/cache_enabled").setChecked(True)
        dialog.widget("streaming/cache_retention_days").setValue(60)
        dialog.save_settings()

        assert dialog_settings.get("streaming/cache_enabled") is True
        assert dialog_settings.get("streaming/cache_retention_days") == 60

    def test_browse_stream_cache_dir_works(
        self, make_dialog, stream_cache_root, tmp_path, mocker
    ):
        picked = tmp_path / "custom-stream-cache"
        picked.mkdir()
        dialog = make_dialog()
        dialog.widget("streaming/cache_enabled").setChecked(True)

        get_dir = mocker.patch(
            "gridplayer.widgets.settings_editors.QFileDialog.getExistingDirectory",
            return_value=str(picked),
        )
        editor = dialog.form_of("streaming/cache_dir").editor("streaming/cache_dir")
        editor.browse.click()

        get_dir.assert_called_once()
        assert dialog.widget("streaming/cache_dir").text() == str(picked)

    def test_clear_stream_cache_in_dialog(self, make_dialog, stream_cache_root):
        _write_entry(
            stream_cache_root,
            "https://example.com/big.mp4",
            video_bytes=b"x" * (1024 * 1024),
        )
        dialog = make_dialog()

        assert self._said(dialog, "1.0 MB")
        assert dialog.streamCacheClear.isEnabled()

        QTest.mouseClick(dialog.streamCacheClear, Qt.MouseButton.LeftButton)

        assert self._said(dialog, "Nothing")
        assert not dialog.streamCacheClear.isEnabled()

    def test_settings_manager_applies_stream_cache_changes(self, mocker):
        current = dict(_default_settings)
        current["streaming/cache_retention_days"] = 14
        mocker.patch.object(
            settings_manager.Settings(), "get", side_effect=current.__getitem__
        )
        apply = mocker.patch.object(stream_cache, "apply_settings")

        parent = QWidget()
        ctx = SimpleNamespace(
            commands=SimpleNamespace(apply_grid_config=lambda config: None),
            grid_state=GridState(),
        )
        manager = settings_manager.SettingsManager(context=ctx, parent=parent)
        manager._keep_parent = parent

        manager._apply_settings(dict(_default_settings))

        apply.assert_called_once_with()
