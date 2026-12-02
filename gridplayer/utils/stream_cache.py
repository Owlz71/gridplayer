"""Local disk cache for played non-live video streams.

When enabled, non-live HTTP/HTTPS streams played once are downloaded in the
background and saved on disk under a hash of their source URL. Playing the
same URL again opens the local copy directly with zero network traffic and
refreshes its last-played timestamp.

Entries not played for longer than the configured retention period are removed
automatically. Live streams are never cached.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urljoin, urlparse

from gridplayer.models.chapter import Chapter
from gridplayer.settings import Settings
from gridplayer.utils import cache
from gridplayer.utils.app_dir import get_app_cache_dir
from gridplayer.utils.network import configure_session
from gridplayer.vlc_player.static import StreamAudio

if TYPE_CHECKING:
    from collections.abc import Callable

    from gridplayer.models.stream import Stream, StreamFragment

_log = logging.getLogger(__name__)

STREAM_CACHE_SETTINGS = (
    "streaming/cache_enabled",
    "streaming/cache_retention_days",
    "streaming/cache_dir",
)

META_FILENAME = "meta.json"
META_VERSION = 1

SECONDS_PER_DAY = 86400
MAX_RETENTION_DAYS = 3650
DOWNLOAD_CHUNK_BYTES = 64 * 1024
MAX_CONCURRENT_DOWNLOADS = 2

# Incomplete directories without meta.json left behind by an interrupted run
ORPHAN_MAX_AGE_S = 3600

# Rate limit background expiry sweeps triggered after downloads complete
_PRUNE_INTERVAL_S = 3600.0

_UNSUPPORTED_PROTOCOLS = frozenset({"dash_proxy", "dash_live"})
_HTTP_PROTOCOLS = frozenset({"direct", "http", "http_hls"})
_HLS_PROTOCOLS = frozenset({"hls", "hls_proxy"})

_MANIFEST_CONTENT_TYPES = (
    "application/vnd.apple.mpegurl",
    "application/x-mpegurl",
    "audio/mpegurl",
    "audio/x-mpegurl",
    "application/dash+xml",
)

_CONTENT_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)")

_MEDIA_EXTENSIONS = frozenset(
    {
        ".mp4",
        ".m4v",
        ".m4a",
        ".mkv",
        ".webm",
        ".mov",
        ".ts",
        ".mts",
        ".m2ts",
        ".ogg",
        ".oga",
        ".ogv",
        ".opus",
        ".mp3",
        ".aac",
        ".flac",
        ".wav",
        ".avi",
        ".flv",
    }
)

_CONTENT_TYPE_EXT = {
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/x-matroska": ".mkv",
    "video/quicktime": ".mov",
    "video/mp2t": ".ts",
    "video/ogg": ".ogv",
    "video/x-flv": ".flv",
    "video/x-msvideo": ".avi",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/webm": ".webm",
    "audio/mpeg": ".mp3",
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/aac": ".aac",
    "audio/flac": ".flac",
    "audio/wav": ".wav",
}


class _DownloadAborted(Exception):
    """Download stopped because the app is shutting down or caching was disabled."""


class _DownloadSkipped(Exception):
    """Stream turned out not to be cacheable (e.g. live or manifest)."""


@dataclass(frozen=True)
class CachedStream:
    """A locally cached video stream ready to be opened without network access."""

    url: str
    video_path: Path
    title: str = ""
    audio_path: Path | None = None
    audio_title: str = ""
    audio_language: str | None = None
    is_audio_only: bool = False
    duration_ms: int = 0
    chapters: tuple[Chapter, ...] = ()

    @property
    def stream_audio(self) -> StreamAudio | None:
        if self.audio_path is None:
            return None

        return StreamAudio(
            uri=str(self.audio_path),
            title=self.audio_title,
            language=self.audio_language,
        )


_lock = threading.Lock()
_prune_lock = threading.Lock()
_in_progress: set[str] = set()
_executor: ThreadPoolExecutor | None = None
_generation = 0
_stop_event = threading.Event()
_last_pruned_at = 0.0


def is_enabled() -> bool:
    return bool(Settings().get("streaming/cache_enabled"))


def retention_days() -> int:
    return int(Settings().get("streaming/cache_retention_days"))


def default_stream_cache_dir() -> Path:
    return get_app_cache_dir() / cache.STREAM_CACHE_DIR


def stream_cache_dir(setting_value: str | None = None) -> Path:
    configured = (
        str(Settings().get("streaming/cache_dir") or "")
        if setting_value is None
        else setting_value
    ).strip()
    if configured:
        return Path(configured).expanduser()

    return default_stream_cache_dir()


# Sites whose links change on every visit (signed CDN tokens, mirrors) but carry a
# stable video id: the cache is keyed by that id, so the page link and the
# short-lived media link of one video are the same entry.
_SITE_ID_PATTERNS = (
    (
        "hanime1",
        re.compile(
            r"^https?://(?:[\w-]+\.)*hanime1\.\w+/watch\?(?:[^#]*&)?v=(\d+)", re.I
        ),
    ),
    (
        "hanime1",
        re.compile(
            r"^https?://(?:[\w-]+\.)*hembed\.com/(?:.*/)?(\d+)(?:-[^/?#]+)?\.\w+", re.I
        ),
    ),
)


def stable_id(url: str) -> str | None:
    """A site's own id for the video behind `url` (e.g. "hanime1:102264"), None
    for a link with no such id."""

    for site, pattern in _SITE_ID_PATTERNS:
        match = pattern.match(url.strip())
        if match:
            return f"{site}:{match.group(1)}"

    return None


def cache_key(url: str) -> str:
    identity = stable_id(url) or url
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]


def _adopt_legacy_entry(root: Path, url: str) -> None:
    """Entries saved before ids were used sit under a hash of the link they were
    saved under, tokens and all: move the one of this video to its id's place."""

    identity = stable_id(url)
    if identity is None:
        return

    entry_dir = root / cache_key(url)
    if (entry_dir / META_FILENAME).exists():
        return

    try:
        candidates = [e for e in os.scandir(root) if e.is_dir(follow_symlinks=False)]
    except OSError:
        return

    for candidate in candidates:
        path = Path(candidate.path)
        if path == entry_dir:
            continue

        try:
            meta = json.loads((path / META_FILENAME).read_text(encoding="utf-8"))
            saved_url = meta.get("url")
        except (OSError, ValueError, AttributeError):
            continue

        if not isinstance(saved_url, str) or stable_id(saved_url) != identity:
            continue

        with _lock:
            if candidate.name in _in_progress or entry_dir.name in _in_progress:
                continue

        # an empty folder in the way (a download that never finished)
        shutil.rmtree(entry_dir, ignore_errors=True)

        with contextlib.suppress(OSError):
            path.replace(entry_dir)
            return


def lookup(url: str) -> CachedStream | None:
    """Return a valid cached copy for `url` if caching is enabled, else None.

    Touches the entry's last-played timestamp on a hit so retention is measured
    from the last time it was played. Deletes expired or broken entries.
    """

    if not is_enabled() or not url:
        return None

    return _lookup_in(stream_cache_dir(), url, retention_days(), touch=True)


def has_valid_entry(url: str, *, ignore_enabled: bool = False) -> bool:
    """Whether `url` currently has a valid, non-expired entry in the stream cache."""

    if (not ignore_enabled and not is_enabled()) or not url:
        return False

    return (
        _lookup_in(stream_cache_dir(), url, retention_days(), touch=False) is not None
    )


def is_downloading(url: str) -> bool:
    """Whether a background download for `url` is currently running."""

    if not url:
        return False

    key = cache_key(url)
    with _lock:
        return key in _in_progress


def _lookup_in(
    root: Path, url: str, max_days: int, *, touch: bool = True
) -> CachedStream | None:
    key = cache_key(url)
    entry_dir = root / key
    meta_path = entry_dir / META_FILENAME

    _adopt_legacy_entry(root, url)

    try:
        meta_stat = meta_path.stat()
    except OSError:
        return None

    if _is_expired(meta_stat.st_mtime, max_days):
        _remove_entry_dir(entry_dir, key)
        return None

    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        _remove_entry_dir(entry_dir, key)
        return None

    entry = _parse_meta(entry_dir, url, meta)
    if entry is None:
        _remove_entry_dir(entry_dir, key)
        return None

    if touch:
        # Record last-played time for retention tracking
        with contextlib.suppress(OSError):
            os.utime(meta_path)

    return entry


def _parse_meta(entry_dir: Path, url: str, meta: object) -> CachedStream | None:
    if not isinstance(meta, dict):
        return None

    video_file = meta.get("video_file")
    if not isinstance(video_file, str) or not video_file:
        return None

    video_path = _safe_entry_file(entry_dir, video_file)
    if video_path is None or not _is_nonempty_file(video_path):
        return None

    audio_path: Path | None = None
    audio_file = meta.get("audio_file")
    if audio_file is not None:
        if not isinstance(audio_file, str) or not audio_file:
            return None
        audio_path = _safe_entry_file(entry_dir, audio_file)
        if audio_path is None or not _is_nonempty_file(audio_path):
            return None

    chapters = _parse_chapters(meta.get("chapters"))

    title = meta.get("title")
    audio_title = meta.get("audio_title")
    audio_language = meta.get("audio_language")
    duration_ms = meta.get("duration_ms")

    return CachedStream(
        url=str(meta.get("url") or url),
        video_path=video_path,
        title=title if isinstance(title, str) else "",
        audio_path=audio_path,
        audio_title=audio_title if isinstance(audio_title, str) else "",
        audio_language=audio_language if isinstance(audio_language, str) else None,
        is_audio_only=bool(meta.get("is_audio_only", False)),
        duration_ms=duration_ms if isinstance(duration_ms, int) else 0,
        chapters=chapters,
    )


def _parse_chapters(raw: object) -> tuple[Chapter, ...]:
    if not isinstance(raw, list):
        return ()

    chapters: list[Chapter] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        start_ms = item.get("start_ms")
        if not isinstance(start_ms, int):
            continue
        name = item.get("name")
        chapters.append(
            Chapter(start_ms=start_ms, name=name if isinstance(name, str) else None)
        )

    return tuple(chapters)


def _safe_entry_file(entry_dir: Path, filename: str) -> Path | None:
    try:
        resolved_dir = entry_dir.resolve()
        candidate = (entry_dir / filename).resolve()
    except OSError:
        return None

    if not candidate.is_relative_to(resolved_dir) or candidate == resolved_dir:
        return None

    return candidate


def _is_nonempty_file(path: Path) -> bool:
    try:
        stat = path.stat()
    except OSError:
        return False

    return path.is_file() and stat.st_size > 0


def _is_expired(mtime: float, max_days: int, now: float | None = None) -> bool:
    if max_days <= 0:
        return False

    current = time.time() if now is None else now
    return (current - mtime) > max_days * SECONDS_PER_DAY


def enqueue_download(
    *,
    url: str,
    stream: Stream,
    headers: dict[str, str] | None = None,
    title: str = "",
    chapters: tuple[Chapter, ...] = (),
    duration_ms: int = 0,
    force: bool = False,
    on_done: Callable[[bool], None] | None = None,
) -> bool:
    """Queue a background download for `stream` under `url`.

    Returns True if a new download job was scheduled, False if caching is
    disabled (unless `force=True` for manual downloads), the protocol is
    unsupported, the URL is already cached, or a download for the same URL
    is already in progress.
    """

    if (not force and not is_enabled()) or not url:
        return False

    if stream.protocol in _UNSUPPORTED_PROTOCOLS:
        return False

    root = stream_cache_dir()
    key = cache_key(url)
    max_days = retention_days()

    _adopt_legacy_entry(root, url)

    meta_path = root / key / META_FILENAME
    try:
        meta_stat = meta_path.stat()
    except OSError:
        meta_stat = None

    if meta_stat is not None and not _is_expired(meta_stat.st_mtime, max_days):
        return False

    with _lock:
        if key in _in_progress:
            return False

        _in_progress.add(key)
        stop_event = _stop_event
        executor = _get_executor_locked()

    try:
        executor.submit(
            _download_worker,
            root=root,
            key=key,
            url=url,
            stream=stream,
            headers=dict(headers) if headers else None,
            title=title,
            chapters=chapters,
            duration_ms=duration_ms,
            stop_event=stop_event,
            force=force,
            on_done=on_done,
        )
    except RuntimeError:
        with _lock:
            _in_progress.discard(key)
        return False

    return True


def kept_bytes() -> int:
    """Total bytes currently stored in the stream cache directory."""

    return _dir_bytes(stream_cache_dir())


def _dir_bytes(folder: Path) -> int:
    total = 0

    try:
        entries = list(os.scandir(folder))
    except OSError:
        return 0

    for entry in entries:
        try:
            if entry.is_dir(follow_symlinks=False):
                total += _dir_bytes(Path(entry.path))
            elif entry.is_file(follow_symlinks=False):
                total += entry.stat(follow_symlinks=False).st_size
        except OSError:
            continue

    return total


def clear() -> None:
    """Cancel active downloads and remove all cached stream files.

    Files currently held open by a player on Windows may be skipped and removed
    on a subsequent cleanup.
    """

    cancel_active_downloads()

    root = stream_cache_dir()

    try:
        entries = list(os.scandir(root))
    except OSError:
        return

    for entry in entries:
        path = Path(entry.path)
        if entry.is_dir(follow_symlinks=False):
            shutil.rmtree(path, ignore_errors=True)
        else:
            with contextlib.suppress(OSError):
                path.unlink()


def prune_expired(*, include_orphans: bool = False) -> int:
    """Delete cached streams whose last-played time exceeds the retention limit.

    Also removes stale incomplete folders without meta.json (all non-active
    incomplete folders when `include_orphans=True`, e.g. on startup).
    Returns the number of removed entries.
    """

    root = stream_cache_dir()
    max_days = retention_days()

    with _prune_lock:
        removed = _prune_in(
            root=root,
            max_days=max_days,
            include_orphans=include_orphans,
        )

    global _last_pruned_at
    _last_pruned_at = time.monotonic()

    return removed


def _prune_in(
    *,
    root: Path,
    max_days: int,
    include_orphans: bool = False,
    now: float | None = None,
) -> int:
    try:
        entries = list(os.scandir(root))
    except OSError:
        return 0

    current = time.time() if now is None else now
    removed = 0

    for entry in entries:
        if not entry.is_dir(follow_symlinks=False):
            continue

        key = entry.name
        with _lock:
            if key in _in_progress:
                continue

        entry_dir = Path(entry.path)
        meta_path = entry_dir / META_FILENAME

        try:
            meta_stat = meta_path.stat()
        except OSError:
            meta_stat = None

        if meta_stat is not None:
            if _is_expired(meta_stat.st_mtime, max_days, now=current):
                shutil.rmtree(entry_dir, ignore_errors=True)
                removed += 1
        else:
            try:
                dir_age = current - entry.stat(follow_symlinks=False).st_mtime
            except OSError:
                continue

            if include_orphans or dir_age > ORPHAN_MAX_AGE_S:
                shutil.rmtree(entry_dir, ignore_errors=True)
                removed += 1

    return removed


def prune_expired_in_background(*, include_orphans: bool = False) -> None:
    threading.Thread(
        target=prune_expired,
        kwargs={"include_orphans": include_orphans},
        name="stream-cache-prune",
        daemon=True,
    ).start()


def apply_settings() -> None:
    """React to stream cache setting changes."""

    if not is_enabled():
        cancel_active_downloads()

    prune_expired_in_background()


def cancel_active_downloads() -> None:
    """Signal currently running background downloads to stop cleanly."""

    global _generation, _stop_event

    with _lock:
        _stop_event.set()
        _generation += 1
        _stop_event = threading.Event()


def shutdown() -> None:
    """Abort background downloads and tear down the worker pool on app exit."""

    global _executor, _generation, _stop_event

    with _lock:
        _stop_event.set()
        _generation += 1
        _stop_event = threading.Event()
        executor = _executor
        _executor = None

    if executor is not None:
        executor.shutdown(wait=False, cancel_futures=True)


def _get_executor_locked() -> ThreadPoolExecutor:
    global _executor

    if _executor is None:
        _executor = ThreadPoolExecutor(
            max_workers=MAX_CONCURRENT_DOWNLOADS,
            thread_name_prefix="stream-cache",
        )

    return _executor


def _remove_entry_dir(entry_dir: Path, key: str) -> None:
    with _lock:
        if key in _in_progress:
            return

    shutil.rmtree(entry_dir, ignore_errors=True)


def _maybe_prune_after_download() -> None:
    if time.monotonic() - _last_pruned_at < _PRUNE_INTERVAL_S:
        return

    prune_expired_in_background()


def _download_worker(
    *,
    root: Path,
    key: str,
    url: str,
    stream: Stream,
    headers: dict[str, str] | None,
    title: str,
    chapters: tuple[Chapter, ...],
    duration_ms: int,
    stop_event: threading.Event,
    force: bool = False,
    on_done: Callable[[bool], None] | None = None,
) -> None:
    entry_dir = root / key
    part_paths: list[Path] = []
    committed = False

    try:
        if stop_event.is_set() or (not force and not is_enabled()):
            return

        entry_dir.mkdir(parents=True, exist_ok=True)

        if stream.audio_tracks:
            video_stream, audio_name, audio_stream = stream.apart()
        else:
            video_stream = stream
            audio_name = ""
            audio_stream = None

        video_filename = _download_stream(
            entry_dir=entry_dir,
            stem="video",
            stream=video_stream,
            headers=headers,
            stop_event=stop_event,
            part_paths=part_paths,
            is_audio=video_stream.is_audio_only,
        )

        audio_filename: str | None = None
        if audio_stream is not None:
            audio_filename = _download_stream(
                entry_dir=entry_dir,
                stem="audio",
                stream=audio_stream,
                headers=headers,
                stop_event=stop_event,
                part_paths=part_paths,
                is_audio=True,
            )

        if stop_event.is_set():
            _log.debug(f"Aborted background cache download for {url}")
            return

        now = time.time()
        meta = {
            "version": META_VERSION,
            "video_id": stable_id(url),
            "url": url,
            "title": title,
            "video_file": video_filename,
            "audio_file": audio_filename,
            "audio_title": audio_name,
            "audio_language": audio_stream.language if audio_stream else None,
            "is_audio_only": video_stream.is_audio_only,
            "duration_ms": duration_ms,
            "chapters": [
                {"start_ms": chapter.start_ms, "name": chapter.name}
                for chapter in chapters
            ],
            "downloaded_at": now,
            "last_played_at": now,
        }

        cache.write_whole(
            entry_dir / META_FILENAME,
            json.dumps(meta, ensure_ascii=False).encode("utf-8"),
        )
        committed = True
        _log.debug(f"Cached stream locally: {url} -> {entry_dir / video_filename}")
        _maybe_prune_after_download()
    except _DownloadAborted:
        _log.debug(f"Aborted background cache download for {url}")
    except _DownloadSkipped as e:
        _log.debug(f"Skipped caching stream {url}: {e}")
    except Exception as e:
        _log.debug(f"Failed to cache stream {url}: {e}")
    finally:
        for part in part_paths:
            with contextlib.suppress(OSError):
                part.unlink()

        if not committed and not (entry_dir / META_FILENAME).is_file():
            shutil.rmtree(entry_dir, ignore_errors=True)

        with _lock:
            _in_progress.discard(key)

        if on_done is not None:
            with contextlib.suppress(Exception):
                on_done(committed)


def _build_session(stream: Stream, headers: dict[str, str] | None):
    from streamlink import Streamlink

    session = Streamlink()
    configure_session(session)

    if headers:
        session.http.headers.update(headers)

    if stream.session and stream.session.session_headers:
        session.http.headers.update(stream.session.session_headers)

    return session


def _download_stream(
    *,
    entry_dir: Path,
    stem: str,
    stream: Stream,
    headers: dict[str, str] | None,
    stop_event: threading.Event,
    part_paths: list[Path],
    is_audio: bool,
) -> str:
    if stop_event.is_set():
        raise _DownloadAborted

    session = _build_session(stream, headers)
    protocol = stream.protocol

    if protocol in _HTTP_PROTOCOLS:
        return _download_http(
            session=session,
            entry_dir=entry_dir,
            stem=stem,
            stream=stream,
            stop_event=stop_event,
            part_paths=part_paths,
            is_audio=is_audio,
        )

    if protocol == "dash":
        return _download_dash(
            session=session,
            entry_dir=entry_dir,
            stem=stem,
            stream=stream,
            stop_event=stop_event,
            part_paths=part_paths,
            is_audio=is_audio,
        )

    if protocol in _HLS_PROTOCOLS:
        return _download_hls(
            session=session,
            entry_dir=entry_dir,
            stem=stem,
            stream=stream,
            stop_event=stop_event,
            part_paths=part_paths,
            is_audio=is_audio,
        )

    raise _DownloadSkipped(f"Unsupported protocol for local cache: {protocol}")


def _new_part_path(entry_dir: Path, stem: str, part_paths: list[Path]) -> Path:
    part = entry_dir / f"{stem}.{os.getpid()}-{threading.get_ident()}.part"
    part_paths.append(part)
    return part


def _commit_part(part: Path, entry_dir: Path, filename: str) -> str:
    if not _is_nonempty_file(part):
        raise OSError("Downloaded stream file is empty")

    target = entry_dir / filename
    part.replace(target)
    return filename


def _guess_extension(url: str, content_type: str | None, *, is_audio: bool) -> str:
    suffix = Path(urlparse(url).path).suffix.lower()
    if suffix in _MEDIA_EXTENSIONS:
        return suffix

    if content_type:
        mime = content_type.split(";", 1)[0].strip().lower()
        if mime in _CONTENT_TYPE_EXT:
            return _CONTENT_TYPE_EXT[mime]

    return ".m4a" if is_audio else ".mp4"


def _is_manifest_response(content_type: str | None) -> bool:
    if not content_type:
        return False

    mime = content_type.split(";", 1)[0].strip().lower()
    return mime in _MANIFEST_CONTENT_TYPES


def _download_http(
    *,
    session,
    entry_dir: Path,
    stem: str,
    stream: Stream,
    stop_event: threading.Event,
    part_paths: list[Path],
    is_audio: bool,
) -> str:
    part = _new_part_path(entry_dir, stem, part_paths)

    if stream.piece_size:
        content_type = _download_http_in_pieces(
            session=session,
            url=stream.url,
            piece_size=stream.piece_size,
            part=part,
            stop_event=stop_event,
        )
    else:
        content_type = _download_http_whole(
            session=session,
            url=stream.url,
            part=part,
            stop_event=stop_event,
        )

    ext = _guess_extension(stream.url, content_type, is_audio=is_audio)
    return _commit_part(part, entry_dir, f"{stem}{ext}")


def _download_http_whole(
    *,
    session,
    url: str,
    part: Path,
    stop_event: threading.Event,
) -> str | None:
    response = session.http.get(url, stream=True)
    with contextlib.closing(response):
        content_type = response.headers.get("Content-Type")
        if _is_manifest_response(content_type):
            raise _DownloadSkipped(f"Manifest response ({content_type})")

        expected = _expected_length(response)
        written = 0

        with part.open("wb") as handle:
            for chunk in response.iter_content(DOWNLOAD_CHUNK_BYTES):
                if stop_event.is_set():
                    raise _DownloadAborted
                if not chunk:
                    continue
                handle.write(chunk)
                written += len(chunk)

        if expected is not None and written < expected:
            raise OSError(f"Truncated download: got {written} of {expected} bytes")

        return content_type


def _download_http_in_pieces(
    *,
    session,
    url: str,
    piece_size: int,
    part: Path,
    stop_event: threading.Event,
) -> str | None:
    at = 0
    whole: int | None = None
    content_type: str | None = None

    with part.open("wb") as handle:
        while True:
            if stop_event.is_set():
                raise _DownloadAborted

            headers = {"Range": f"bytes={at}-{at + piece_size - 1}"}
            response = session.http.get(url, headers=headers, stream=True)

            with contextlib.closing(response):
                if at == 0:
                    content_type = response.headers.get("Content-Type")
                    if _is_manifest_response(content_type):
                        raise _DownloadSkipped(f"Manifest response ({content_type})")

                if response.status_code == 206:
                    match = _CONTENT_RANGE.fullmatch(
                        response.headers.get("Content-Range", "").strip()
                    )
                    if match is None:
                        raise OSError("Missing Content-Range on 206 response")
                    range_start = int(match[1])
                    whole = int(match[3])
                    if range_start != at:
                        raise OSError(
                            f"Unexpected range start {range_start}, expected {at}"
                        )
                elif at == 0:
                    # Server ignored Range and sent the entire file at once
                    whole = _expected_length(response)
                else:
                    raise OSError(
                        f"Expected 206 Partial Content at byte {at}, got {response.status_code}"
                    )

                piece_written = 0
                for chunk in response.iter_content(DOWNLOAD_CHUNK_BYTES):
                    if stop_event.is_set():
                        raise _DownloadAborted
                    if not chunk:
                        continue
                    handle.write(chunk)
                    at += len(chunk)
                    piece_written += len(chunk)

                if response.status_code != 206:
                    if whole is not None and at < whole:
                        raise OSError(f"Truncated download: got {at} of {whole} bytes")
                    break

                if piece_written == 0:
                    raise OSError(f"Empty piece received at byte {at}")

                if whole is not None and at >= whole:
                    break

    return content_type


def _expected_length(response) -> int | None:
    # Content-Length measures the wire payload, not decoded bytes when compressed
    if response.headers.get("Content-Encoding"):
        return None

    try:
        length = int(response.headers.get("Content-Length", ""))
    except ValueError:
        return None

    return length if length > 0 else None


def _download_dash(
    *,
    session,
    entry_dir: Path,
    stem: str,
    stream: Stream,
    stop_event: threading.Event,
    part_paths: list[Path],
    is_audio: bool,
) -> str:
    if not stream.fragments:
        raise _DownloadSkipped("DASH stream has no fragments")

    part = _new_part_path(entry_dir, stem, part_paths)
    fragments: list[StreamFragment] = []
    if stream.init_fragment is not None:
        fragments.append(stream.init_fragment)
    fragments.extend(stream.fragments)

    content_type: str | None = None
    with part.open("wb") as handle:
        for fragment in fragments:
            if stop_event.is_set():
                raise _DownloadAborted

            req_headers = (
                {"Range": f"bytes={fragment.byterange}"} if fragment.byterange else None
            )
            response = session.http.get(fragment.url, headers=req_headers, stream=True)
            with contextlib.closing(response):
                if content_type is None:
                    content_type = response.headers.get("Content-Type")
                for chunk in response.iter_content(DOWNLOAD_CHUNK_BYTES):
                    if stop_event.is_set():
                        raise _DownloadAborted
                    if chunk:
                        handle.write(chunk)

    ext = _guess_extension(fragments[0].url, content_type, is_audio=is_audio)
    return _commit_part(part, entry_dir, f"{stem}{ext}")


def _download_hls(
    *,
    session,
    entry_dir: Path,
    stem: str,
    stream: Stream,
    stop_event: threading.Event,
    part_paths: list[Path],
    is_audio: bool,
) -> str:
    from streamlink.stream.hls import HLSStream, parse_m3u8

    media_url = stream.url
    response = session.http.get(media_url)
    playlist = parse_m3u8(response.text, urljoin(response.url, "."))

    # If a master playlist was passed, follow its highest-bandwidth variant
    if playlist.playlists and not playlist.segments:
        variant = max(
            playlist.playlists,
            key=lambda p: getattr(p.stream_info, "bandwidth", 0) or 0,
        )
        media_url = variant.uri
        response = session.http.get(media_url)
        playlist = parse_m3u8(response.text, urljoin(response.url, "."))

    is_vod = playlist.is_endlist or playlist.playlist_type == "VOD"
    if not is_vod or not playlist.segments:
        raise _DownloadSkipped("HLS stream is live or has no segments")

    has_init_map = any(segment.map is not None for segment in playlist.segments)
    is_encrypted = any(
        segment.key is not None
        and segment.key.method
        and segment.key.method.upper() != "NONE"
        for segment in playlist.segments
    )

    part = _new_part_path(entry_dir, stem, part_paths)

    if is_encrypted:
        hls_stream = HLSStream(session, media_url, force_restart=False)
        fd = hls_stream.open()
        with contextlib.closing(fd), part.open("wb") as handle:
            while True:
                if stop_event.is_set():
                    raise _DownloadAborted
                data = fd.read(DOWNLOAD_CHUNK_BYTES)
                if not data:
                    break
                handle.write(data)
    else:
        last_map_key: tuple[str, object] | None = None
        with part.open("wb") as handle:
            for segment in playlist.segments:
                if stop_event.is_set():
                    raise _DownloadAborted

                if segment.map is not None:
                    map_key = (segment.map.uri, segment.map.byterange)
                    if map_key != last_map_key:
                        _write_hls_resource(
                            session=session,
                            uri=segment.map.uri,
                            byterange=segment.map.byterange,
                            handle=handle,
                            stop_event=stop_event,
                        )
                        last_map_key = map_key

                _write_hls_resource(
                    session=session,
                    uri=segment.uri,
                    byterange=segment.byterange,
                    handle=handle,
                    stop_event=stop_event,
                )

    ext = ".m4a" if (is_audio and has_init_map) else (".mp4" if has_init_map else ".ts")
    return _commit_part(part, entry_dir, f"{stem}{ext}")


def _write_hls_resource(
    *,
    session,
    uri: str,
    byterange,
    handle,
    stop_event: threading.Event,
) -> None:
    req_headers = None
    if byterange is not None and getattr(byterange, "range", None) is not None:
        offset = getattr(byterange, "offset", 0) or 0
        end = offset + byterange.range - 1
        req_headers = {"Range": f"bytes={offset}-{end}"}

    response = session.http.get(uri, headers=req_headers, stream=True)
    with contextlib.closing(response):
        for chunk in response.iter_content(DOWNLOAD_CHUNK_BYTES):
            if stop_event.is_set():
                raise _DownloadAborted
            if chunk:
                handle.write(chunk)
