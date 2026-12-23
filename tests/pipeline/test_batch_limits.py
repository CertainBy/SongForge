"""Exercise real publication and SQLite allocation at the two independent batch limits."""

from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from songforge.domain import shengyu
from songforge.domain.models import ArtifactRole, AudioProbeInfo
from songforge.domain.workspace import PortableWorkspace
from songforge.pipeline.runner import artifact
from songforge.storage import reconcile, release
from songforge.storage.db import Database, digest


def _draft(db, number):
    sid = f"压力测试 {number:03}"
    root = db.workspace.review_dir / sid
    root.mkdir()
    audio = root / "audio.wav"
    lyric = root / "words.lrc"
    sf.write(audio, np.full(800, number, dtype=np.int16), 8000)
    lyric.write_text("[00:00.00]短句", encoding="utf8")
    with db.conn:
        db.conn.execute(
            """INSERT INTO songs(song_id,source_path,input_sha256,artist,title,album,
            safe_stem,duration_sec,draft_status,revision)
            VALUES(?,?,?,'歌手',?,'',?,0.1,'ready',1)""",
            (sid, str(audio), digest(audio), sid, sid),
        )
        for role in (ArtifactRole.ORIGINAL, ArtifactRole.ACCOMPANIMENT):
            db.put(artifact(sid, 1, role, audio, duration=0.1))
        db.put(artifact(sid, 1, ArtifactRole.LYRICS, lyric))
    return sid, 2 * audio.stat().st_size + lyric.stat().st_size


def _inspect(path: Path) -> AudioProbeInfo:
    # Avoid spawning hundreds of processes. Validate the actual staged PCM headers.
    audio = sf.info(path)
    return AudioProbeInfo(
        str(path),
        "wav",
        "wav",
        "pcm_s16le",
        audio.samplerate,
        audio.channels,
        audio.duration,
        path.stat().st_size,
    )


@pytest.mark.parametrize("limit", ["count", "bytes"])
def test_sqlite_release_first_fits_exactly_then_spills_without_reshuffle(
    limit, tmp_path, monkeypatch
):
    ws = PortableWorkspace(tmp_path)
    db = Database(ws, probe_audio=_inspect)
    prior = 99 if limit == "count" else 10
    try:
        sizes: list[int] = []
        for i in range(prior):
            sid, suite_size = _draft(db, i)
            sizes.append(suite_size)
            release.publish(db, sid)
        last, size = _draft(db, prior)
        byte_cap = sum(sizes) + size
        if limit == "bytes":
            # Keep SQLite and disk 100% consistent while exercising the exact byte ceiling.
            monkeypatch.setattr(shengyu, "SHENGYU_MAX_BATCH_BYTES", byte_cap)
        release.publish(db, last)
        (first,) = db.batches()
        assert db.batch_warnings == ()
        assert first.batch_id == "B0001" and first.song_count == prior + 1
        assert first.total_bytes == (byte_cap if limit == "bytes" else 100 * size)
        first_dir = ws.batch_dir("B0001")
        files = {f.relative_to(first_dir): f.stat().st_ino for f in first_dir.glob("*/*")}
        assert len(files) == (prior + 1) * 3
        extra_id, _ = _draft(db, prior + 1)
        release.publish(db, extra_id)
        assert db.batch_warnings == ()
        assert db.batches()[0] == first
        assert db.batches()[1].batch_id == "B0002"
        assert db.batches()[1].song_ids == (extra_id,)
        assert (ws.batch_dir("B0002") / extra_id).is_dir()
        assert files == {f.relative_to(first_dir): f.stat().st_ino for f in first_dir.glob("*/*")}
        assert not list(ws.archive_dir.iterdir())
        assert not list(ws.work_dir.iterdir())
        assert (
            db.conn.execute(
                "SELECT count(*) FROM release_journal WHERE state='committed'"
            ).fetchone()[0]
            == prior + 2
        )
    finally:
        db.close()
    reopened = Database(ws, readonly=True)
    try:
        assert reopened.batches()[0] == first
        assert reopened.song(extra_id).summary.published_batch_id == "B0002"
        assert not reopened.conn.execute("PRAGMA foreign_key_check").fetchall()
    finally:
        reopened.close()


def test_fresh_db_skips_preexisting_100_song_batch_and_warns(tmp_path):
    ws = PortableWorkspace(tmp_path)
    ws.ensure_directories()
    preexisting = ws.batch_dir("B0001")
    preexisting.mkdir(parents=True)
    snapshot: dict[Path, tuple[int, bytes]] = {}
    for i in range(100):
        song_dir = preexisting / f"历史歌曲 {i:03}"
        song_dir.mkdir()
        for suffix, payload in (
            (".wav", f"orig-{i}".encode()),
            ("_伴奏.mp3", f"acc-{i}".encode()),
            (".lrc", f"[00:00.00]第{i}首".encode()),
        ):
            fp = song_dir / f"历史歌曲 {i:03}{suffix}"
            fp.write_bytes(payload)
            snapshot[fp.relative_to(preexisting)] = (fp.stat().st_ino, payload)

    db = Database(ws, probe_audio=_inspect)
    try:
        release.reconcile_startup(db)
        assert db.batch_warnings
        assert any("B0001" in msg for msg in db.batch_warnings)

        sid1, _ = _draft(db, 201)
        sid2, _ = _draft(db, 202)
        release.publish(db, sid1)
        release.publish(db, sid2)

        assert db.batches()[0].batch_id == "B0002"
        assert set(db.batches()[0].song_ids) == {sid1, sid2}
        assert (ws.batch_dir("B0002") / sid1).is_dir()
        assert (ws.batch_dir("B0002") / sid2).is_dir()
        assert db.batch_warnings
        assert any("B0001" in msg for msg in db.batch_warnings)

        # Preexisting 100-song B0001 directory and every file inside remain completely untouched
        actual = {
            f.relative_to(preexisting): (f.stat().st_ino, f.read_bytes())
            for f in preexisting.glob("*/*")
        }
        assert actual == snapshot

        # Removing the unmanaged directory resolves the warning on next reconciliation
        for f in preexisting.glob("*/*"):
            f.unlink()
        for d in preexisting.iterdir():
            d.rmdir()
        preexisting.rmdir()
        reconcile.reconcile_batches(db)
        assert db.batch_warnings == ()
    finally:
        db.close()
