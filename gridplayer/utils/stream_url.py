"""Detect direct video and streaming media URLs (e.g. from the clipboard)."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlparse

from gridplayer.params.extensions import SUPPORTED_VIDEO_EXT

DIRECT_STREAM_SCHEMES = frozenset(
    {"rtsp", "rtmp", "rtmps", "rtp", "udp", "mms", "mmsh"}
)
HTTP_SCHEMES = frozenset({"http", "https"})

# Streaming manifest extensions beyond container video formats
STREAM_MANIFEST_EXT = frozenset({"m3u8", "mpd", "ism", "f4m"})
VIDEO_STREAM_EXT = frozenset(SUPPORTED_VIDEO_EXT | STREAM_MANIFEST_EXT)

_QUERY_FILE_KEYS = frozenset(
    {"file", "filename", "name", "video", "src", "source", "stream"}
)
_QUERY_FORMAT_KEYS = frozenset({"format", "ext", "type"})
_QUERY_FORMAT_VALUES = frozenset(
    {"mp4", "m3u8", "mpd", "webm", "mkv", "flv", "ts", "mov", "m4v"}
)
_QUERY_MIME_KEYS = frozenset({"mime", "content-type", "content_type"})
_STREAM_MIMES = frozenset(
    {
        "application/vnd.apple.mpegurl",
        "application/x-mpegurl",
        "application/dash+xml",
    }
)


def _strip_wrappers(text: str) -> str:
    url = text.strip()
    if len(url) >= 2 and (
        (url[0] == '"' and url[-1] == '"')
        or (url[0] == "'" and url[-1] == "'")
        or (url[0] == "<" and url[-1] == ">")
    ):
        url = url[1:-1].strip()
    return url


def is_video_stream_url(text: str) -> bool:
    """Whether `text` is a single URL pointing to a video file or video stream."""

    url = _strip_wrappers(text)
    if not url or any(ch.isspace() for ch in url):
        return False

    try:
        parsed = urlparse(url)
    except ValueError:
        return False

    scheme = parsed.scheme.lower()
    if not parsed.netloc:
        return False

    if scheme in DIRECT_STREAM_SCHEMES:
        return True

    if scheme not in HTTP_SCHEMES:
        return False

    if _path_has_video_ext(parsed.path):
        return True

    return _query_has_video_hint(parsed.query)


def extract_video_stream_urls(text: str) -> list[str]:
    """Return deduplicated video stream URLs when every non-empty line is one.

    Requiring every non-empty line to match prevents copying normal prose,
    code, or web pages that happen to mention a video URL from hijacking
    playback.
    """

    lines = [_strip_wrappers(line) for line in text.splitlines() if line.strip()]
    if not lines:
        return []

    if not all(is_video_stream_url(line) for line in lines):
        return []

    return list(dict.fromkeys(lines))


def _path_has_video_ext(path: str) -> bool:
    cleaned = unquote(path).rstrip("/")
    if not cleaned:
        return False

    # Strip matrix/CDN suffixes like ".mp4;token=..." or ".mp4,12345"
    last_segment = cleaned.rsplit("/", 1)[-1].split(";", 1)[0].split(",", 1)[0]
    ext = Path(last_segment).suffix.lstrip(".").lower()
    return ext in VIDEO_STREAM_EXT


def _query_has_video_hint(query: str) -> bool:
    if not query:
        return False

    for raw_key, raw_value in parse_qsl(query, keep_blank_values=False):
        key = raw_key.lower()
        value = raw_value.strip()

        if key in _QUERY_FILE_KEYS and _path_has_video_ext(value):
            return True

        if (
            key in _QUERY_FORMAT_KEYS
            and value.lstrip(".").lower() in _QUERY_FORMAT_VALUES
        ):
            return True

        if key in _QUERY_MIME_KEYS:
            mime = value.split(";", 1)[0].strip().lower()
            if mime.startswith("video/") or mime in _STREAM_MIMES:
                return True

    return False
