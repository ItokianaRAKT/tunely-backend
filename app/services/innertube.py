import json
import re
from functools import lru_cache
from typing import Any
from urllib.parse import quote_plus
from urllib.request import Request, urlopen

DEFAULT_MAX_DURATION_SECONDS = 600


def _first_int(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return None
    return None


def _parse_duration_seconds(raw: Any) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        if re.fullmatch(r"\d+", text):
            return int(text)
        match = re.search(r"(\d+)", text)
        if match:
            return int(match.group(1))
    return _first_int(raw)


@lru_cache(maxsize=256)
def resolve_youtube_video_id(
    title: str,
    artist: str | None = None,
    max_duration_seconds: int = DEFAULT_MAX_DURATION_SECONDS,
) -> str | None:
    query = " ".join(part for part in [title, artist] if part and part.strip())
    if not query:
        return None

    search_url = "https://www.youtube.com/results?search_query=" + quote_plus(query)
    request = Request(search_url, headers={"User-Agent": "Mozilla/5.0"})

    try:
        with urlopen(request, timeout=10) as response:
            html = response.read().decode("utf-8", errors="ignore")
    except Exception:
        return None

    matches = re.findall(r'"videoId":"([A-Za-z0-9_-]{11})"', html)
    seen: set[str] = set()
    for video_id in matches:
        if video_id in seen:
            continue
        seen.add(video_id)
        if not video_id:
            continue

        details = fetch_youtube_video_metadata(video_id)
        duration = details.get("duration_seconds")
        if duration is None:
            return video_id
        if duration <= 0 or duration > max_duration_seconds:
            continue
        return video_id

    return None


@lru_cache(maxsize=512)
def fetch_youtube_video_metadata(video_id: str) -> dict[str, Any]:
    endpoint = (
        "https://www.youtube.com/oembed?format=json&url=https://www.youtube.com/watch?v="
        + quote_plus(video_id)
    )
    request = Request(endpoint, headers={"User-Agent": "Mozilla/5.0"})

    try:
        with urlopen(request, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8", errors="ignore"))
    except Exception:
        return {
            "video_id": video_id,
            "title": "",
            "artist": "",
            "artwork_url": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
            "duration_seconds": None,
        }

    return {
        "video_id": video_id,
        "title": payload.get("title") or "",
        "artist": payload.get("author_name") or "",
        "artwork_url": payload.get("thumbnail_url") or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
        "duration_seconds": None,
    }


def resolve_track_metadata(
    title: str,
    artist: str | None = None,
    *,
    max_duration_seconds: int = DEFAULT_MAX_DURATION_SECONDS,
) -> dict[str, Any] | None:
    query = " ".join(part for part in (title, artist) if part and part.strip())
    if not query:
        return None

    video_id = resolve_youtube_video_id(title, artist, max_duration_seconds=max_duration_seconds)
    if not video_id:
        return None

    details = fetch_youtube_video_metadata(video_id)
    normalized_title = (details.get("title") or title).strip() or title
    normalized_artist = (details.get("artist") or artist or "Unknown artist").strip() or "Unknown artist"

    duration = details.get("duration_seconds")
    if duration is None:
        duration = 0

    return {
        "video_id": video_id,
        "title": normalized_title,
        "artist": normalized_artist,
        "artwork_url": details.get("artwork_url")
        or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
        "duration_seconds": int(duration),
    }


def search_video_id(
    title: str,
    artist: str | None = None,
    *,
    max_duration_seconds: int = DEFAULT_MAX_DURATION_SECONDS,
) -> str | None:
    return resolve_youtube_video_id(title, artist, max_duration_seconds=max_duration_seconds)


def build_youtube_watch_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


__all__ = [
    "DEFAULT_MAX_DURATION_SECONDS",
    "build_youtube_watch_url",
    "fetch_youtube_video_metadata",
    "resolve_track_metadata",
    "resolve_youtube_video_id",
    "search_video_id",
]
