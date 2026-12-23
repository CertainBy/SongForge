import httpx
import pytest

from songforge.adapters.lrclib import LyricsUnavailable, clean_title, lookup_lyrics
from songforge.domain.models import SongMetadata

TAGS = SongMetadata("Band", "My Song (Official Music Video)", "Record", 100.15, "private-path.mp3")
ROW = dict(
    artistName="Band", trackName="My Song", duration=100, id=42, syncedLyrics="[00:01.00]abc"
)


def test_only_allowed_metadata_and_get_first():
    def handler(request):
        assert request.method == "GET" and request.content == b""
        assert request.url.path == "/api/get"
        assert dict(request.url.params) == dict(
            artist_name="Band", track_name="My Song", album_name="Record", duration="100"
        )
        return httpx.Response(200, json=ROW)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = lookup_lyrics(TAGS, client=client)
        assert result.record_id == 42 and not result.needs_review
        assert result.duration_delta == pytest.approx(0.15)
        assert TAGS.title.endswith("(Official Music Video)")
        with pytest.raises(TypeError):
            lookup_lyrics(b"audio", client=client)


def test_search_ranks_and_rejects_wrong_versions():
    def handler(request):
        if request.url.path.endswith("get"):
            return httpx.Response(404)
        assert set(request.url.params) == {"artist_name", "track_name"}
        return httpx.Response(
            200,
            json=[
                dict(ROW, id=1, trackName="My Song (Live)"),
                dict(ROW, id=2, duration=105),
                dict(ROW, id=3, duration=103),
                dict(ROW, id=4, syncedLyrics=None),
                dict(ROW, id=5, syncedLyrics="[09:00]too late"),
            ],
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = lookup_lyrics(TAGS, client=client)
        assert result.record_id == 3 and result.endpoint == "search" and result.needs_review
    assert clean_title("Song (Live) [Official Video]") == "Song (Live)"


@pytest.mark.parametrize(
    "changes",
    [
        dict(duration=200),
        dict(trackName="My Song (Remix)"),
        dict(instrumental=True),
        dict(syncedLyrics="unsynced"),
        dict(artistName="other"),
        dict(id=None),
    ],
)
def test_no_good_candidates(changes):
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=dict(ROW, **changes)))
    ) as client:
        assert lookup_lyrics(TAGS, client=client) is None


def test_rate_limit_is_not_a_miss():
    def respond(request):
        assert request.url.path.endswith("get")
        return httpx.Response(429)

    with (
        httpx.Client(transport=httpx.MockTransport(respond)) as client,
        pytest.raises(LyricsUnavailable),
    ):
        lookup_lyrics(TAGS, client=client)
