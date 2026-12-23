"""Metadata-only LRCLIB lookup. No file access or modification of source tags."""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher

import httpx

from songforge.domain.models import SongMetadata
from songforge.domain.shengyu import validate_lrc_content

_NOISE = re.compile(
    r"\s*[\[(（]\s*(?:official\s+)?(?:music\s+video|video|audio|lyric[s]?(?:\s+video)?|"
    r"visuali[sz]er|hd|4k)(?:\s+(?:hd|4k))?\s*[\])）]",
    re.I,
)
_VERSION = re.compile(
    r"\b(live|remix|acoustic|demo|karaoke|instrumental|cover|remaster(?:ed)?|"
    r"radio edit|sped up|slowed|unplugged|extended|mono)\b|现场|翻唱|伴奏",
    re.I,
)


class LyricsUnavailable(RuntimeError):
    """Search failed. Let the pipeline choose local ASR rather than cache a miss."""


@dataclass(frozen=True, slots=True)
class LyricsMatch:
    record_id: int
    synced_lyrics: str
    endpoint: str
    duration_delta: float
    confidence: float
    needs_review: bool


def clean_title(title: str) -> str:
    return " ".join(_NOISE.sub(" ", title).split())


def _normal(text):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).casefold())


def _versions(text):
    return {m.group(0).casefold() for m in _VERSION.finditer(text)}


def _match(meta: SongMetadata, row: dict, endpoint: str) -> LyricsMatch | None:
    if row.get("instrumental") or not isinstance(row.get("syncedLyrics"), str):
        return None
    lrc = row["syncedLyrics"].strip()
    if not lrc or validate_lrc_content(lrc, meta.duration_sec):
        return None
    name = row.get("trackName") or row.get("name")
    artist = row.get("artistName")
    if not isinstance(name, str) or not isinstance(artist, str):
        return None
    title = clean_title(meta.title)
    if _versions(title) != _versions(name):
        return None
    try:
        delta = abs(float(row["duration"]) - meta.duration_sec)
        record = int(row["id"])
    except (ValueError, KeyError, TypeError, OverflowError):
        return None
    if not math.isfinite(delta) or delta > 5:
        return None

    def similarity(a, b):
        return SequenceMatcher(None, _normal(a), _normal(b), autojunk=False).ratio()

    song = similarity(title, clean_title(name))
    singer = similarity(meta.artist, artist)
    if song < 0.8 or singer < 0.72:
        return None
    # Ranking heuristic, not a calibrated probability. Never silently switch versions.
    score = 0.45 * song + 0.30 * singer + 0.25 * max(0.0, 1 - delta / 5)
    return LyricsMatch(
        record,
        lrc,
        endpoint,
        delta,
        round(score, 4),
        delta > 1.5 or song < 0.98 or singer < 0.95 or score < 0.92,
    )


def lookup_lyrics(
    metadata: SongMetadata, *, client: httpx.Client | None = None
) -> LyricsMatch | None:
    """Only send the explicit whitelist. A caller-supplied client remains caller-owned."""
    if not isinstance(metadata, SongMetadata):
        raise TypeError("只允许传入 SongMetadata")
    title = clean_title(metadata.title)
    artist = metadata.artist.strip()
    if not (
        _normal(artist)
        and _normal(title)
        and math.isfinite(metadata.duration_sec)
        and metadata.duration_sec > 0
    ):
        return None
    if client is None:
        with httpx.Client(timeout=12, trust_env=False) as owned:
            return lookup_lyrics(metadata, client=owned)
    params = {"artist_name": artist, "track_name": title}
    exact = {**params, "duration": round(metadata.duration_sec)}
    if metadata.album.strip():
        exact["album_name"] = metadata.album.strip()
    candidates = []
    for endpoint, query in [("get", exact), ("search", params)]:
        try:
            response = client.get(
                "https://lrclib.net/api/" + endpoint,
                params=query,
                headers={"User-Agent": "SongForge/0.1 (local synced lyrics lookup)"},
                follow_redirects=False,
            )
            if response.status_code == 404:
                continue
            response.raise_for_status()
            rows = response.json()
            if isinstance(rows, dict):
                rows = [rows]
            if not isinstance(rows, list):
                raise ValueError("unexpected LRCLIB response")
        except (httpx.HTTPError, ValueError) as error:
            if (
                endpoint == "get"
                and getattr(getattr(error, "response", None), "status_code", 0) != 429
            ):
                continue
            if candidates:
                break
            raise LyricsUnavailable("LRCLIB 暂时不可用，请保留本地识别回退") from error
        for row in rows:
            if isinstance(row, dict) and (item := _match(metadata, row, endpoint)):
                candidates.append(item)
                if endpoint == "get" and not item.needs_review:
                    return item
    return max(candidates, key=lambda item: (item.confidence, -item.duration_delta), default=None)
