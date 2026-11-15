"""Minimal InnerTube client used to resolve tracks at playback time.

Only two calls are needed:
- ``search_video`` to find a video id from a title/artist text, skipping
  shorts and long films so the picked video fits a listening room, and
  matching the official duration when the client knows it;
- ``get_video`` to read the duration of a video that is about to play.
"""

from dataclasses import dataclass

import httpx

INNERTUBE_KEY = "AIzaSyAO_FJ2SlqU8Q4STEHLGCilw_Y9_11qcW8"
SEARCH_URL = f"https://www.youtube.com/youtubei/v1/search?key={INNERTUBE_KEY}"
PLAYER_URL = f"https://www.youtube.com/youtubei/v1/player?key={INNERTUBE_KEY}"
CLIENT_CONTEXT = {
    "client": {"clientName": "WEB", "clientVersion": "2.20240101.00.00"}
}
TIMEOUT_SECONDS = 10.0

# Search results outside this range are skipped: a short is not worth a
# queue slot and a long film would stall the room for hours. Bounds are
# inclusive.
MIN_DURATION_SECONDS = 10
MAX_DURATION_SECONDS = 10 * 60

# How far a result may stray from the official duration when it is known
# (iTunes trackTimeMillis). A few seconds of difference is normal between
# editions; a remix, a cover or a clip with a spoken intro falls far
# outside. The margin stays below LOCK_LEAD_SECONDS (20) so the T-20s lock
# still fires before the real video ends.
DURATION_MARGIN_SECONDS = 15


class InnerTubeError(Exception):
    """Raised when InnerTube cannot be reached or returns garbage."""


@dataclass
class VideoResult:
    video_id: str
    title: str
    channel: str
    duration_seconds: int | None


def parse_duration(text: str | None) -> int | None:
    """Convert ``"3:34"`` or ``"1:02:03"`` into seconds. Returns None if invalid."""
    if not text:
        return None
    parts = text.strip().split(":")
    if not parts or len(parts) > 3 or not all(p.isdigit() for p in parts):
        return None
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + int(part)
    return seconds


def _walk(node, key: str):
    """Yield every value stored under ``key`` anywhere in a JSON document."""
    if isinstance(node, dict):
        for name, value in node.items():
            if name == key:
                yield value
            yield from _walk(value, key)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item, key)


def _text(node: dict | None) -> str:
    """Extract a plain string from an InnerTube text node."""
    if not isinstance(node, dict):
        return ""
    if isinstance(node.get("simpleText"), str):
        return node["simpleText"]
    runs = node.get("runs")
    if isinstance(runs, list):
        return "".join(run.get("text", "") for run in runs if isinstance(run, dict))
    return ""


async def _post(url: str, payload: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
            response = await client.post(url, json=payload)
            response.raise_for_status()
            return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise InnerTubeError(str(exc)) from exc


async def search_video(
    title: str,
    artist: str = "",
    expected_duration: int | None = None,
) -> VideoResult | None:
    """Find the best matching video for a title/artist pair.

    Results shorter than 10 seconds, longer than 10 minutes or without a
    known duration (shorts, live streams, full films) are skipped: the next
    search result is tried instead.

    When ``expected_duration`` carries the official length of the track,
    only results within ``DURATION_MARGIN_SECONDS`` of it are kept, so a
    typo or an ambiguous query cannot land on a remix, an amateur cover or
    a clip whose spoken intro would shift the music.

    Returns None when InnerTube answers but no video passes the filters.
    Raises InnerTubeError when the request itself fails.
    """
    query = f"{title} {artist}".strip()
    if not query:
        return None

    data = await _post(
        SEARCH_URL,
        {"context": CLIENT_CONTEXT, "query": query},
    )

    for renderer in _walk(data, "videoRenderer"):
        video_id = renderer.get("videoId")
        if not video_id:
            continue
        duration = parse_duration(_text(renderer.get("lengthText")))
        if duration is None or not MIN_DURATION_SECONDS <= duration <= MAX_DURATION_SECONDS:
            continue
        if (
            expected_duration is not None
            and abs(duration - expected_duration) > DURATION_MARGIN_SECONDS
        ):
            continue
        return VideoResult(
            video_id=video_id,
            title=_text(renderer.get("title")),
            channel=_text(renderer.get("longBylineText"))
            or _text(renderer.get("ownerText")),
            duration_seconds=duration,
        )
    return None


async def get_video(video_id: str) -> VideoResult | None:
    """Read the metadata (notably the duration) of a known video id.

    Returns None when InnerTube answers but the video is unknown.
    Raises InnerTubeError when the request itself fails.
    """
    if not video_id:
        return None

    data = await _post(
        PLAYER_URL,
        {"context": CLIENT_CONTEXT, "videoId": video_id},
    )

    details = data.get("videoDetails")
    if not isinstance(details, dict):
        return None

    raw_length = details.get("lengthSeconds")
    duration = None
    if isinstance(raw_length, str) and raw_length.isdigit():
        duration = int(raw_length)

    return VideoResult(
        video_id=video_id,
        title=details.get("title", ""),
        channel=details.get("author", ""),
        duration_seconds=duration,
    )
