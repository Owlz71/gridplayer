"""Discover all locally remembered videos (across playlists, stream cache, and
recent videos), extract native thumbnails, and delete items to the Recycle Bin.
"""

from __future__ import annotations

import contextlib
import ctypes
import json
import logging
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from PyQt6.QtCore import QBuffer, QIODevice
from PyQt6.QtGui import QImage

from gridplayer.params.extensions import SUPPORTED_VIDEO_EXT
from gridplayer.settings import Settings
from gridplayer.utils import cache, stream_cache
from gridplayer.utils.app_dir import (
    PLAYLISTS_DIR_NAME,
    get_app_data_dir,
    get_playlists_dir,
)
from gridplayer.utils.misc import is_url
from gridplayer.utils.trash import move_to_trash

_log = logging.getLogger(__name__)

LIBRARY_THUMBS_CACHE = "library_thumbs"
LIBRARY_SHAPES_CACHE = "library_shapes"
THUMB_WIDTH = 320
THUMB_HEIGHT = 180

_VIDEO_SUFFIXES = frozenset(f".{ext.lower()}" for ext in SUPPORTED_VIDEO_EXT)


@dataclass(frozen=True)
class LibraryVideo:
    """A locally stored video known to GridPlayer."""

    key: str
    path: Path
    title: str
    source_url: str | None = None
    cache_entry_dir: Path | None = None
    file_size: int = 0
    mtime: float = 0.0
    playlists: tuple[str, ...] = ()

    @property
    def open_uri(self) -> Path | str:
        return self.source_url if self.source_url else self.path


@dataclass(frozen=True)
class LibraryPlaylist:
    """A saved .gpls playlist known to GridPlayer."""

    key: str
    path: Path
    name: str
    video_count: int = 0
    preview_paths: tuple[Path, ...] = ()
    mtime: float = 0.0


def _canonical_key(path: Path) -> str:
    try:
        resolved = os.path.realpath(path)
    except OSError:
        resolved = str(path)
    return os.path.normcase(resolved)


def _is_video_file(path: Path) -> bool:
    return path.suffix.lower() in _VIDEO_SUFFIXES and path.is_file()


def _resolve_local_uri(raw_uri: str, base_dir: Path | None) -> Path | None:
    text = str(raw_uri).strip()
    if not text or is_url(text):
        return None
    if text.lower().startswith("file://"):
        parsed = urlparse(text)
        file_path = parsed.path
        if sys.platform == "win32" and file_path.startswith("/") and len(file_path) > 2:
            file_path = file_path[1:]
        candidate = Path(file_path)
    else:
        candidate = Path(text)

    if not candidate.is_absolute() and base_dir is not None:
        candidate = base_dir / candidate

    return candidate


def _all_playlist_paths() -> list[Path]:
    candidates: list[Path] = []

    for folder in (get_playlists_dir(), get_app_data_dir() / PLAYLISTS_DIR_NAME):
        if folder.is_dir():
            with contextlib.suppress(OSError):
                candidates.extend(sorted(folder.glob("*.gpls")))

    recent_playlists = Settings().get("recent_list_playlists") or []
    candidates.extend(Path(str(item)) for item in recent_playlists if item)

    last_playlist = Settings().get("last_playlist")
    if last_playlist:
        candidates.append(Path(str(last_playlist)))

    seen: set[str] = set()
    unique: list[Path] = []
    for p in candidates:
        if not p.is_file():
            continue
        k = _canonical_key(p)
        if k not in seen:
            seen.add(k)
            unique.append(p)
    return unique


def _extract_playlist_entries(gpls_path: Path) -> list[tuple[str, str]]:
    """Return (raw_uri, optional_title) pairs referenced by a .gpls file."""
    try:
        raw = gpls_path.read_text(encoding="utf-8-sig")
    except OSError:
        return []

    stripped = raw.lstrip()
    entries: list[tuple[str, str]] = []

    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
        except ValueError:
            return []

        if not isinstance(data, dict):
            return []

        def _collect_video_list(items) -> None:
            if not isinstance(items, list):
                return
            for item in items:
                if not isinstance(item, dict):
                    continue
                uri = item.get("uri")
                if isinstance(uri, str) and uri.strip():
                    title = item.get("title")
                    entries.append(
                        (uri.strip(), title.strip() if isinstance(title, str) else "")
                    )

        _collect_video_list(data.get("videos"))

        snapshots = data.get("snapshots")
        if isinstance(snapshots, dict):
            for snap in snapshots.values():
                if isinstance(snap, dict):
                    _collect_video_list(snap.get("videos"))

        lists = data.get("lists")
        if isinstance(lists, list):
            for media_list in lists:
                if isinstance(media_list, dict):
                    _collect_video_list(media_list.get("items"))

        return entries

    # Legacy INI-style .gpls
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", ";", "[")):
            continue
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k.strip().lower() in ("path", "uri"):
            val = v.strip().strip('"').strip("'")
            if val:
                entries.append((val, ""))

    return entries


def _discover_cached_streams() -> dict[str, LibraryVideo]:
    """Scan local stream cache directory for all complete cached video files."""
    by_key: dict[str, LibraryVideo] = {}
    root = stream_cache.stream_cache_dir()
    if not root.is_dir():
        return by_key

    try:
        entries = list(root.iterdir())
    except OSError:
        return by_key

    for entry_dir in entries:
        if not entry_dir.is_dir():
            continue
        meta_path = entry_dir / stream_cache.META_FILENAME
        if not meta_path.is_file():
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(meta, dict):
            continue

        url = meta.get("url")
        if not isinstance(url, str) or not url.strip():
            continue

        cached = stream_cache._parse_meta(entry_dir, url.strip(), meta)
        if cached is None or not cached.video_path.is_file():
            continue

        try:
            st = cached.video_path.stat()
            size, mtime = st.st_size, st.st_mtime
        except OSError:
            size, mtime = 0, 0.0

        key = _canonical_key(cached.video_path)
        title = cached.title.strip() or cached.video_path.stem
        by_key[key] = LibraryVideo(
            key=key,
            path=cached.video_path,
            title=title,
            source_url=cached.url,
            cache_entry_dir=entry_dir,
            file_size=size,
            mtime=mtime,
        )

    return by_key


def discover_library_videos() -> list[LibraryVideo]:
    """Collect all locally remembered videos across playlists, cache, and recents."""
    items: dict[str, LibraryVideo] = _discover_cached_streams()
    url_to_key: dict[str, str] = {
        v.source_url: k for k, v in items.items() if v.source_url
    }
    playlist_refs: dict[str, list[str]] = {}

    def _add_playlist_ref(key: str, playlist_name: str) -> None:
        refs = playlist_refs.setdefault(key, [])
        if playlist_name not in refs:
            refs.append(playlist_name)

    def _register_local(
        path: Path, *, title: str = "", playlist_name: str | None = None
    ) -> None:
        if not _is_video_file(path):
            return
        key = _canonical_key(path)
        if key not in items:
            try:
                st = path.stat()
                size, mtime = st.st_size, st.st_mtime
            except OSError:
                size, mtime = 0, 0.0
            items[key] = LibraryVideo(
                key=key,
                path=path,
                title=title.strip() or path.stem,
                file_size=size,
                mtime=mtime,
            )
        elif title.strip() and items[key].title == items[key].path.stem:
            cur = items[key]
            items[key] = LibraryVideo(
                key=cur.key,
                path=cur.path,
                title=title.strip(),
                source_url=cur.source_url,
                cache_entry_dir=cur.cache_entry_dir,
                file_size=cur.file_size,
                mtime=cur.mtime,
            )

        if playlist_name:
            _add_playlist_ref(key, playlist_name)

    def _register_uri(
        raw_uri: str,
        *,
        base_dir: Path | None = None,
        title: str = "",
        playlist_name: str | None = None,
    ) -> None:
        if is_url(raw_uri):
            key = url_to_key.get(raw_uri)
            if key is None:
                cached = stream_cache.lookup(raw_uri)
                if cached is not None and cached.video_path.is_file():
                    key = _canonical_key(cached.video_path)
                    if key not in items:
                        try:
                            st = cached.video_path.stat()
                            size, mtime = st.st_size, st.st_mtime
                        except OSError:
                            size, mtime = 0, 0.0
                        items[key] = LibraryVideo(
                            key=key,
                            path=cached.video_path,
                            title=cached.title.strip()
                            or title.strip()
                            or cached.video_path.stem,
                            source_url=raw_uri,
                            cache_entry_dir=cached.video_path.parent,
                            file_size=size,
                            mtime=mtime,
                        )
                    url_to_key[raw_uri] = key

            if key is not None and playlist_name:
                _add_playlist_ref(key, playlist_name)
            return

        local_path = _resolve_local_uri(raw_uri, base_dir)
        if local_path is not None:
            _register_local(local_path, title=title, playlist_name=playlist_name)

    # 1. All saved & recent playlists
    for gpls_path in _all_playlist_paths():
        pl_name = gpls_path.stem
        for raw_uri, title in _extract_playlist_entries(gpls_path):
            _register_uri(
                raw_uri, base_dir=gpls_path.parent, title=title, playlist_name=pl_name
            )

    # 2. Recent videos list
    recent_videos = Settings().get("recent_list_videos") or []
    for entry in recent_videos:
        if entry:
            _register_uri(str(entry))

    result = [
        LibraryVideo(
            key=v.key,
            path=v.path,
            title=v.title,
            source_url=v.source_url,
            cache_entry_dir=v.cache_entry_dir,
            file_size=v.file_size,
            mtime=v.mtime,
            playlists=tuple(playlist_refs.get(k, ())),
        )
        for k, v in items.items()
    ]
    result.sort(key=lambda item: item.mtime, reverse=True)
    return result


def discover_library_playlists() -> list[LibraryPlaylist]:
    """Collect all saved/recent .gpls playlists with up to 4 local preview video paths."""
    cached_by_url: dict[str, Path] = {
        v.source_url: v.path
        for v in _discover_cached_streams().values()
        if v.source_url
    }

    playlists: list[LibraryPlaylist] = []
    for gpls_path in _all_playlist_paths():
        entries = _extract_playlist_entries(gpls_path)
        previews: list[Path] = []
        seen_previews: set[str] = set()
        for raw_uri, _title in entries:
            if len(previews) >= 4:
                break
            candidate: Path | None
            if is_url(raw_uri):
                candidate = cached_by_url.get(raw_uri)
            else:
                candidate = _resolve_local_uri(raw_uri, gpls_path.parent)
            if candidate is not None and _is_video_file(candidate):
                ck = _canonical_key(candidate)
                if ck not in seen_previews:
                    seen_previews.add(ck)
                    previews.append(candidate)

        try:
            mtime = gpls_path.stat().st_mtime
        except OSError:
            mtime = 0.0

        playlists.append(
            LibraryPlaylist(
                key=_canonical_key(gpls_path),
                path=gpls_path,
                name=gpls_path.stem,
                video_count=len(entries),
                preview_paths=tuple(previews),
                mtime=mtime,
            )
        )

    playlists.sort(key=lambda item: item.mtime, reverse=True)
    return playlists


def delete_library_playlist(
    entry: LibraryPlaylist, done: Callable[[bool], None]
) -> None:
    """Move a .gpls playlist file to the Recycle Bin and prune it from recents."""
    if not entry.path.exists():
        _prune_from_recent_playlists(entry)
        done(True)
        return

    def _after(is_moved: bool) -> None:
        if is_moved:
            _prune_from_recent_playlists(entry)
        done(is_moved)

    move_to_trash(entry.path, _after)


def _prune_from_recent_playlists(entry: LibraryPlaylist) -> None:
    recent = Settings().get("recent_list_playlists")
    if recent:
        kept = [
            item
            for item in recent
            if item and _canonical_key(Path(str(item))) != entry.key
        ]
        if len(kept) != len(recent):
            with contextlib.suppress(Exception):
                Settings().set("recent_list_playlists", type(recent)(kept))

    last = Settings().get("last_playlist")
    if last and _canonical_key(Path(str(last))) == entry.key:
        Settings().set("last_playlist", "")
        Settings().sync()


def delete_library_video(entry: LibraryVideo, done: Callable[[bool], None]) -> None:
    """Move the video file (or its stream cache folder) to the Recycle Bin."""
    target = (
        entry.cache_entry_dir
        if entry.cache_entry_dir is not None and entry.cache_entry_dir.is_dir()
        else entry.path
    )

    if not target.exists():
        _prune_from_recent_videos(entry)
        done(True)
        return

    def _after(is_moved: bool) -> None:
        if is_moved:
            _prune_from_recent_videos(entry)
        done(is_moved)

    move_to_trash(target, _after)


def _prune_from_recent_videos(entry: LibraryVideo) -> None:
    recent = Settings().get("recent_list_videos")
    if not recent:
        return

    drop_keys = {entry.key}
    drop_urls = {entry.source_url} if entry.source_url else set()

    changed = False
    kept = []
    for item in recent:
        text = str(item)
        if text in drop_urls:
            changed = True
            continue
        if not is_url(text) and _canonical_key(Path(text)) in drop_keys:
            changed = True
            continue
        kept.append(item)

    if changed:
        with contextlib.suppress(Exception):
            recent_cls = type(recent)
            Settings().set("recent_list_videos", recent_cls(kept))


def format_file_size(num_bytes: int) -> str:
    if num_bytes <= 0:
        return ""
    units = ("B", "KB", "MB", "GB", "TB")
    size = float(num_bytes)
    for unit in units:
        if size < 1024.0 or unit == units[-1]:
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024.0
    return ""


def _thumb_cache_key(path: Path, width: int, height: int) -> str | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return f"{_canonical_key(path)}|{st.st_mtime_ns}|{st.st_size}|{width}x{height}"


def _shape_cache_key(path: Path) -> str | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return f"{_canonical_key(path)}|{st.st_mtime_ns}|{st.st_size}"


def remember_video_shape(path: Path, width: int, height: int) -> float | None:
    """Persist a video's aspect ratio (width / height) in the lightweight disk cache."""
    if width <= 0 or height <= 0:
        return None
    shape = round(float(width) / float(height), 4)
    key = _shape_cache_key(path)
    if key is not None:
        cache.keep(LIBRARY_SHAPES_CACHE, key, str(shape).encode("ascii"))
    return shape


def get_video_shape(path: Path, *, probe: bool = True) -> float | None:
    """Return cached aspect ratio (w/h) for a local video, optionally probing via thumbnail."""
    key = _shape_cache_key(path)
    if key is not None:
        raw = cache.cached(LIBRARY_SHAPES_CACHE, key)
        if raw:
            with contextlib.suppress(ValueError):
                val = float(raw.decode("ascii"))
                if val > 0:
                    return val

    if not probe or not path.is_file():
        return None

    img = extract_local_video_thumbnail(path, THUMB_WIDTH, THUMB_HEIGHT)
    if img is not None and not img.isNull() and img.height() > 0:
        return remember_video_shape(path, img.width(), img.height())
    return None


def extract_local_video_thumbnail(
    path: Path, width: int = THUMB_WIDTH, height: int = THUMB_HEIGHT
) -> QImage | None:
    """Extract a thumbnail for a local video file, using disk cache + Windows Shell."""
    cache_key = _thumb_cache_key(path, width, height)
    if cache_key is not None:
        cached_bytes = cache.cached(LIBRARY_THUMBS_CACHE, cache_key)
        if cached_bytes:
            img = QImage()
            if img.loadFromData(cached_bytes):
                remember_video_shape(path, img.width(), img.height())
                return img

    img = _extract_windows_shell_thumbnail(path, width, height)
    if img is None or img.isNull():
        return None

    remember_video_shape(path, img.width(), img.height())

    if cache_key is not None:
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        if img.save(buf, "PNG"):
            cache.keep(LIBRARY_THUMBS_CACHE, cache_key, bytes(buf.data()))

    return img


def _extract_windows_shell_thumbnail(
    path: Path, width: int, height: int
) -> QImage | None:
    if sys.platform != "win32" or not path.is_file():
        return None

    from ctypes import wintypes

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class _SIZE(ctypes.Structure):
        _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]

    class _BITMAP(ctypes.Structure):
        _fields_ = [
            ("bmType", wintypes.LONG),
            ("bmWidth", wintypes.LONG),
            ("bmHeight", wintypes.LONG),
            ("bmWidthBytes", wintypes.LONG),
            ("bmPlanes", wintypes.WORD),
            ("bmBitsPixel", wintypes.WORD),
            ("bmBits", wintypes.LPVOID),
        ]

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    ole32 = ctypes.OleDLL("ole32")
    shell32 = ctypes.OleDLL("shell32")
    gdi32 = ctypes.WinDLL("gdi32")

    iid_factory = _GUID(
        0xBCC18B79,
        0xBA16,
        0x442F,
        (ctypes.c_ubyte * 8)(0x80, 0xC4, 0x8A, 0x59, 0xC3, 0x0C, 0x46, 0x3B),
    )

    co_init_hr = ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
    did_init = co_init_hr in (0, 1)

    item_ptr = ctypes.c_void_p()
    hbm = wintypes.HBITMAP()
    try:
        try:
            shell32.SHCreateItemFromParsingName(
                str(path.resolve()),
                None,
                ctypes.byref(iid_factory),
                ctypes.byref(item_ptr),
            )
        except OSError:
            return None

        if not item_ptr.value:
            return None

        vtable = ctypes.cast(
            ctypes.cast(item_ptr, ctypes.POINTER(ctypes.c_void_p))[0],
            ctypes.POINTER(ctypes.c_void_p),
        )
        get_image = ctypes.WINFUNCTYPE(
            ctypes.HRESULT,
            ctypes.c_void_p,
            _SIZE,
            wintypes.UINT,
            ctypes.POINTER(wintypes.HBITMAP),
        )(vtable[3])

        # Prefer real video thumbnail (SIIGBF_THUMBNAILONLY | SIIGBF_BIGGERSIZEOK)
        size = _SIZE(width, height)
        got = False
        for flags in (0x08 | 0x01, 0x08, 0x00):
            try:
                get_image(item_ptr, size, flags, ctypes.byref(hbm))
                if hbm.value:
                    got = True
                    break
            except OSError:
                continue

        if not got or not hbm.value:
            return None

        bm = _BITMAP()
        if not gdi32.GetObjectW(hbm, ctypes.sizeof(bm), ctypes.byref(bm)):
            return None

        bw, bh = int(bm.bmWidth), int(bm.bmHeight)
        if bw <= 0 or bh <= 0:
            return None

        bmi = _BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.biWidth = bw
        bmi.biHeight = -bh  # top-down DIB
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0  # BI_RGB

        buf = (ctypes.c_ubyte * (bw * bh * 4))()
        hdc = gdi32.CreateCompatibleDC(None)
        if not hdc:
            return None
        try:
            lines = gdi32.GetDIBits(
                hdc, hbm, 0, bh, ctypes.byref(buf), ctypes.byref(bmi), 0
            )
            if lines <= 0:
                return None
        finally:
            gdi32.DeleteDC(hdc)

        # Format_RGB32 ignores zeroed alpha channels from Shell video thumbnails
        img = QImage(bytes(buf), bw, bh, bw * 4, QImage.Format.Format_RGB32)
        return img.copy()
    finally:
        if hbm.value:
            gdi32.DeleteObject(hbm)
        if item_ptr.value:
            vtable = ctypes.cast(
                ctypes.cast(item_ptr, ctypes.POINTER(ctypes.c_void_p))[0],
                ctypes.POINTER(ctypes.c_void_p),
            )
            release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtable[2])
            release(item_ptr)
        if did_init:
            ole32.CoUninitialize()
