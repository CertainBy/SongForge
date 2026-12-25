"""Index local input bytes without following links or writing next to source material."""

from __future__ import annotations

import math
from pathlib import Path

from songforge.adapters import ffmpeg
from songforge.domain.models import ArtifactRecord, ArtifactRole, SongMetadata
from songforge.domain.shengyu import (
    SHENGYU_MAX_DURATION_SEC,
    SHENGYU_SUPPORTED_EXTENSIONS,
    build_safe_stem,
    parse_artist_title_from_filename,
)
from songforge.storage.db import Database, digest

_EXTENSIONS = SHENGYU_SUPPORTED_EXTENSIONS | {
    "wma",
    "aif",
    "aiff",
    "m4b",
    "mp4",
    "alac",
    "ape",
    "wv",
}


def sidecar(path: Path):
    local = path.with_suffix(".lrc")
    if not local.exists() and (upper := path.with_suffix(".LRC")).exists():
        local = upper
    if local.is_file() and not local.is_symlink():
        return str(local), digest(local)
    return None, None


def probe_source(path: Path, tools: ffmpeg.Tools) -> ffmpeg.ProbedAudio:
    """Use the same localized validation at scan time and for every retry."""
    try:
        info = ffmpeg.probe_audio(path, tools=tools)
    except ffmpeg.AudioTimeout:
        raise
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        raise ffmpeg.AudioError("无法解码原唱音频，请检查文件是否损坏或格式是否受支持") from exc
    if not math.isfinite(info.duration_sec) or info.duration_sec <= 0:
        raise ffmpeg.AudioError("原唱解码时长无效")
    return info


def duration_error(duration: float) -> str:
    if duration > SHENGYU_MAX_DURATION_SEC:
        return "原唱超过 15 分钟（900 秒）上限，已停止处理"
    return ""


def candidates(workspace, paths, check=lambda: None, on_error=None):
    pending = [Path(p).absolute() for p in paths] or [workspace.input_dir]
    seen = set()
    while pending:
        check()
        p = pending.pop()
        try:
            if (
                p.is_symlink()
                or p.is_junction()
                or workspace.is_excluded_input_path(p)
                or p in seen
            ):
                continue
            seen.add(p)
            if p.is_dir():
                pending.extend(sorted(p.iterdir(), reverse=True))
            elif p.is_file() and p.suffix.lower().lstrip(".") in _EXTENSIONS:
                yield p
        except OSError as exc:
            if not on_error:
                raise
            on_error(f"无法访问输入目录或文件 {p.name}：{exc}")


def scan_inputs(db: Database, paths, *, check=lambda: None, on_error=None):
    tools = ffmpeg.discover_tools(db.workspace.root)
    result = set()
    stems = db.stems()
    for path in candidates(db.workspace, paths, check, on_error):
        try:
            sha = digest(path)
            if sha in result:
                continue
            previous = db.conn.execute(
                "SELECT * FROM songs WHERE input_sha256=?", (sha,)
            ).fetchone()
            lrc, lhash = sidecar(path)
            if previous and previous["duration_sec"] > 0:
                # The source digest already matches. Don't decode the historical
                # recording again just to check its path and sidecar.
                duration = previous["duration_sec"]
                size = path.stat().st_size
                problem = duration_error(duration)
                if previous["source_path"] == str(path) and previous["lrc_hash"] == lhash:
                    result.add(sha)
                    yield db.song(previous["song_id"]).summary
                    continue
            else:
                try:
                    info = probe_source(path, tools)
                    m, duration, size = info.metadata, info.duration_sec, info.size_bytes
                    problem = duration_error(duration)
                except ffmpeg.AudioError as exc:
                    # Keep a stable fingerprint so RetryFailed can find it after restarting.
                    m = SongMetadata(*parse_artist_title_from_filename(path.name))
                    duration, size, problem = 0.0, path.stat().st_size, str(exc)
            check()
            with db.conn:
                if previous:
                    sid = previous["song_id"]
                    changes = dict(source_path=str(path), lrc_path=lrc, lrc_hash=lhash)
                    lyrics_changed = (
                        previous["lrc_hash"] != lhash and not previous["manual_lyrics_locked"]
                    )
                    if (
                        not problem
                        and not previous["manual_draft"]
                        and (previous["duration_sec"] == 0 or lyrics_changed)
                    ):
                        changes.update(
                            duration_sec=duration,
                            lyrics_state="pending",
                            progress_pct=0,
                            draft_status="pending",
                            hard_errors=(),
                            status_message_zh="",
                        )
                        if previous["duration_sec"] == 0:
                            changes.update(artist=m.artist, title=m.title, album=m.album)
                    db.update(sid, **changes)
                else:
                    stem = build_safe_stem(m.artist, m.title, existing_stems=stems)
                    stems.add(stem)
                    # Freeze the first unique safe stem as the portable directory ID.
                    # Future metadata edits change paired filenames, never the ID.
                    sid = stem
                    db.conn.execute(
                        """INSERT INTO songs(song_id,source_path,input_sha256,
                        artist,title,album,safe_stem,duration_sec,lrc_path,lrc_hash)
                        VALUES(?,?,?,?,?,?,?,?,?,?)""",
                        (
                            sid,
                            str(path),
                            sha,
                            m.artist,
                            m.title,
                            m.album,
                            stem,
                            duration,
                            lrc,
                            lhash,
                        ),
                    )
                if problem:
                    db.update(
                        sid,
                        draft_status="failed",
                        hard_errors=(problem,),
                        progress_pct=0,
                        status_message_zh=problem,
                    )
                db.put(
                    ArtifactRecord(
                        sid,
                        db.song(sid).revision,
                        ArtifactRole.SOURCE,
                        str(path),
                        size,
                        sha,
                        duration or None,
                        "scan",
                    )
                )
            result.add(sha)
            yield db.song(sid).summary
        except (OSError, ValueError, RuntimeError) as exc:
            if not on_error:
                raise
            on_error(f"{path.name}：{exc}")
