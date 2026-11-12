import asyncio
import json

import pytest

from app.services import innertube
from app.services.innertube import InnerTubeError, VideoResult


def test_parse_duration_minutes_and_seconds():
    assert innertube.parse_duration("3:34") == 214
    assert innertube.parse_duration("0:45") == 45


def test_parse_duration_with_hours():
    assert innertube.parse_duration("1:02:03") == 3723


def test_parse_duration_invalid_inputs():
    assert innertube.parse_duration(None) is None
    assert innertube.parse_duration("") is None
    assert innertube.parse_duration("abc") is None
    assert innertube.parse_duration("12:34:56:78") is None


SEARCH_PAYLOAD = {
    "contents": {
        "tabbedSearchResultsRenderer": {
            "tabs": [
                {
                    "tabRenderer": {
                        "content": {
                            "sectionListRenderer": {
                                "contents": [
                                    {
                                        "itemSectionRenderer": {
                                            "contents": [
                                                {
                                                    "videoRenderer": {
                                                        "videoId": "dQw4w9WgXcQ",
                                                        "title": {
                                                            "runs": [
                                                                {"text": "Never Gonna Give You Up"}
                                                            ]
                                                        },
                                                        "longBylineText": {
                                                            "runs": [{"text": "Rick Astley"}]
                                                        },
                                                        "lengthText": {"simpleText": "3:34"},
                                                    }
                                                }
                                            ]
                                        }
                                    }
                                ]
                            }
                        }
                    }
                }
            ]
        }
    }
}


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise innertube.httpx.HTTPStatusError(
                "boom", request=None, response=None
            )

    def json(self):
        return self._payload


class FakeClient:
    """Stand-in for httpx.AsyncClient capturing the outgoing request."""

    def __init__(self, payload, error=None):
        self.payload = payload
        self.error = error
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, json=None):
        self.calls.append((url, json))
        if self.error:
            raise self.error
        return FakeResponse(self.payload)


def test_search_video_returns_first_result(monkeypatch):
    client = FakeClient(SEARCH_PAYLOAD)
    monkeypatch.setattr(innertube.httpx, "AsyncClient", lambda **kwargs: client)

    result = asyncio.run(innertube.search_video("Never Gonna Give You Up", "Rick Astley"))

    assert isinstance(result, VideoResult)
    assert result.video_id == "dQw4w9WgXcQ"
    assert result.title == "Never Gonna Give You Up"
    assert result.channel == "Rick Astley"
    assert result.duration_seconds == 214

    sent_query = client.calls[0][1]["query"]
    assert sent_query == "Never Gonna Give You Up Rick Astley"


def test_search_video_without_artist(monkeypatch):
    client = FakeClient(SEARCH_PAYLOAD)
    monkeypatch.setattr(innertube.httpx, "AsyncClient", lambda **kwargs: client)

    asyncio.run(innertube.search_video("Solo Title"))
    assert client.calls[0][1]["query"] == "Solo Title"


def test_search_video_returns_none_when_no_result(monkeypatch):
    client = FakeClient({"contents": {}})
    monkeypatch.setattr(innertube.httpx, "AsyncClient", lambda **kwargs: client)

    assert asyncio.run(innertube.search_video("nothing")) is None


def test_search_video_raises_on_transport_error(monkeypatch):
    client = FakeClient({}, error=innertube.httpx.ConnectError("offline"))
    monkeypatch.setattr(innertube.httpx, "AsyncClient", lambda **kwargs: client)

    with pytest.raises(InnerTubeError):
        asyncio.run(innertube.search_video("x"))


PLAYER_PAYLOAD = {
    "videoDetails": {
        "videoId": "abc123",
        "title": "A Title",
        "author": "An Artist",
        "lengthSeconds": "213",
    }
}


def test_get_video_returns_duration_in_seconds(monkeypatch):
    client = FakeClient(PLAYER_PAYLOAD)
    monkeypatch.setattr(innertube.httpx, "AsyncClient", lambda **kwargs: client)

    result = asyncio.run(innertube.get_video("abc123"))
    assert result.duration_seconds == 213
    assert result.title == "A Title"
    assert client.calls[0][1]["videoId"] == "abc123"


def test_get_video_returns_none_for_unknown_video(monkeypatch):
    client = FakeClient({})
    monkeypatch.setattr(innertube.httpx, "AsyncClient", lambda **kwargs: client)

    assert asyncio.run(innertube.get_video("abc123")) is None


def test_get_video_without_id_short_circuits(monkeypatch):
    def fail(**kwargs):
        raise AssertionError("no request should be sent")

    monkeypatch.setattr(innertube.httpx, "AsyncClient", fail)

    assert asyncio.run(innertube.get_video("")) is None


def test_walk_and_text_helpers():
    found = list(innertube._walk(json.loads(json.dumps(SEARCH_PAYLOAD)), "videoRenderer"))
    assert len(found) == 1
    assert innertube._text({"simpleText": "plain"}) == "plain"
    assert innertube._text({"runs": [{"text": "a"}, {"text": "b"}]}) == "ab"
    assert innertube._text(None) == ""
