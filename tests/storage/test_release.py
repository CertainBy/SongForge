import os
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from songforge.adapters import ffmpeg
from songforge.domain import shengyu
from songforge.domain.models import ArtifactRole as R
from songforge.domain.models import AudioProbeInfo, ReviewFlag
from songforge.domain.protocol import SaveReviewCommand, WorkerSettings
from songforge.domain.workspace import PortableWorkspace
from songforge.pipeline.review import detail, save_review
from songforge.pipeline.runner import artifact
from songforge.pipeline.scanner import scan_inputs
from songforge.storage import reconcile, release, settings
from songforge.storage.db import Database, digest


def _add_ready_song(
    db: Database,
    name: str,
    *,
    fill: float = 0.0,
    lyrics_bytes: bytes | None = b"[00:00.00]first",
    review_flags: tuple[ReviewFlag, ...] = (),
) -> str:
    ws = db.workspace
    source = ws.input_dir / f"{name}.wav"
    sf.write(source, np.full(44100, fill, dtype=np.float32), 44100)
    scanned = [s for s in scan_inputs(db, [str(source)]) if s.source_path == str(source)]
    sid = scanned[0].song_id
    folder = ws.review_dir / sid / "1"
    folder.mkdir(parents=True, exist_ok=True)
    audio = folder / "orig.wav"
    audio.write_bytes(source.read_bytes())
    with db.conn:
        rev = db.fork(sid)
        db.put(artifact(sid, rev, R.ORIGINAL, audio, duration=1.0))
        db.put(artifact(sid, rev, R.ACCOMPANIMENT, audio, duration=1.0))
        if lyrics_bytes is not None:
            lyrics = folder / "lyrics.lrc"
            lyrics.write_bytes(lyrics_bytes)
            db.put(artifact(sid, rev, R.LYRICS, lyrics))
        db.update(
            sid,
            draft_status="review" if review_flags else "ready",
            review_flags=review_flags,
        )
    return sid


@pytest.fixture
def draft(tmp_path):
    ws = PortableWorkspace(tmp_path)
    db = Database(ws, probe_audio=ffmpeg.probe_audio)
    try:
        sid = _add_ready_song(db, "artist - title")
        yield db, sid, ws.batch_dir("B0001") / sid
    finally:
        db.close()


def test_wal_fk_config_and_recovery(draft, monkeypatch):
    db, sid, _ = draft
    ws = db.workspace
    assert db.conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert db.conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    cfg = WorkerSettings(force_cpu=True)
    settings.save_settings(ws.config_path, cfg)

    def denied(*a):
        raise PermissionError()

    monkeypatch.setattr(settings.os, "replace", denied)
    with pytest.raises(PermissionError):
        settings.save_settings(ws.config_path, WorkerSettings())
    assert settings.load_settings(ws.config_path) == cfg
    orphan = ws.work_dir / ("f" * 32)
    orphan.mkdir()
    foreign = ws.work_dir / "unrelated"
    foreign.mkdir()
    with db.conn:
        db.enqueue(sid)
        db.update(sid, draft_status="processing")
    release.reconcile_startup(db)
    assert not orphan.exists() and foreign.is_dir()
    assert db.song(sid).summary.draft_status == "pending"
    assert db.conn.execute("select status from tasks").fetchone()[0] == "cancelled"
    assert db.batch_warnings == ()


def test_publish_archive_and_prevent_overwriting_external_edits(draft):
    db, sid, target = draft
    release.publish(db, sid)
    assert db.song(sid).summary.status_message_zh == "已发布至批次 B0001"
    assert len(list(target.iterdir())) == 3
    assert db.song(sid).summary.published_original_sha256 == digest(next(target.glob("*.wav")))
    save_review(db, SaveReviewCommand("save", sid, "[00:00.1]second", publish_now=True))
    old = next(db.workspace.archive_dir.glob("*/*.lrc"))
    assert old.read_bytes() == b"[00:00.00]first"
    assert db.batches()[0].song_count == 1
    assert db.batches()[0].total_bytes == sum(p.stat().st_size for p in target.iterdir())
    current = next(target.glob("*.lrc"))
    current.write_bytes(b"USER EDIT")
    with pytest.raises(release.ReleaseError, match="外部修改"):
        release.publish(db, sid, force=True)
    assert current.read_bytes() == b"USER EDIT"
    assert db.batch_warnings and any("B0001" in w for w in db.batch_warnings)


def test_missing_suite_keeps_its_batch_and_blocks_republication(draft):
    db, sid, target = draft
    release.publish(db, sid)
    backup = db.workspace.root / "missing-suite"
    target.rename(backup)
    with pytest.raises(release.ReleaseError, match="B0001"):
        release.publish(db, sid, force=True)
    assert db.song(sid).summary.published_batch_id == "B0001"
    assert not db.batches() and db.batch_warnings
    assert not db.workspace.batch_dir("B0002").exists()
    backup.rename(target)
    reconcile.reconcile_batches(db)
    assert db.batches()[0].song_ids == (sid,)
    assert not db.batch_warnings


def test_equal_size_change_with_restored_mtime_blocks_batch(draft):
    db, sid, target = draft
    release.publish(db, sid)
    lyrics = next(target.glob("*.lrc"))
    before = lyrics.stat()
    lyrics.write_bytes(b"[00:00.00]other")
    os.utime(lyrics, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert lyrics.stat().st_size == before.st_size
    reconcile.reconcile_batches(db)
    assert not db.batches()
    assert any("B0001" in message for message in db.batch_warnings)
    assert lyrics.read_bytes() == b"[00:00.00]other"


def test_failed_directory_swap_restores_old(draft, monkeypatch):
    db, sid, target = draft
    release.publish(db, sid)
    save_review(db, SaveReviewCommand("save", sid, "[00:00.01]second"))
    rename = Path.rename

    def fail_stage(src, dst):
        if src.parent == db.workspace.work_dir:
            raise PermissionError("occupied")
        return rename(src, dst)

    monkeypatch.setattr(Path, "rename", fail_stage)
    with pytest.raises(PermissionError):
        release.publish(db, sid, force=True)
    assert next(target.glob("*.lrc")).read_bytes() == b"[00:00.00]first"
    assert db.song(sid).summary.published_revision == 1
    assert not list(db.workspace.work_dir.iterdir())
    assert (
        db.conn.execute("SELECT state FROM release_journal ORDER BY rowid DESC").fetchone()[0]
        == "rolled_back"
    )


def test_crash_after_cross_batch_swap_reconciles_twice(draft, monkeypatch):
    db, sid, old = draft
    other = _add_ready_song(db, "other - track", fill=0.2)
    release.publish(db, sid)
    release.publish(db, other)
    current_total = db.batches()[0].total_bytes
    # Fit both songs exactly as published; a longer lyric pushes `sid` cleanly to B0002.
    monkeypatch.setattr(shengyu, "SHENGYU_MAX_BATCH_BYTES", current_total)

    save_review(db, SaveReviewCommand("save", sid, "[00:00.01]" + ("新歌词" * 40)))

    class Crash(BaseException):
        pass

    def crash(*a):
        raise Crash()

    monkeypatch.setattr(release, "_commit", crash)
    with pytest.raises(Crash):
        release.publish(db, sid, force=True)
    new = db.workspace.batch_dir("B0002") / old.name
    assert new.exists() and not old.exists()
    db.close()
    reopened = Database(db.workspace, probe_audio=ffmpeg.probe_audio)
    try:
        release.reconcile_startup(reopened)
        release.reconcile_startup(reopened)
        assert old.exists() and not new.exists()
        assert reopened.song(sid).summary.manual_draft
        assert reopened.song(sid).summary.draft_status == "review"
        assert not db.workspace.batch_dir("B0002").exists()
        assert next(old.glob("*.lrc")).read_bytes() == b"[00:00.00]first"
        assert reopened.song(sid).summary.published_batch_id == "B0001"
        assert reopened.batch_warnings == ()
        assert not list(db.workspace.work_dir.iterdir())
    finally:
        reopened.close()


def test_unconfigured_probe_fails_and_incompatible_codec_is_hard_rejected(tmp_path):
    ws = PortableWorkspace(tmp_path)
    unconfigured = Database(ws)
    try:
        sid = _add_ready_song(unconfigured, "probe - test")
        with pytest.raises(RuntimeError, match="音频校验"):
            release.validate_draft(unconfigured, sid)
    finally:
        unconfigured.close()

    def bad_codec_probe(path: Path) -> AudioProbeInfo:
        return AudioProbeInfo(
            str(path),
            "m4a",
            "mov,mp4,m4a,3gp,3g2,mj2",
            "alac",
            44100,
            2,
            1.0,
            path.stat().st_size,
        )

    db = Database(ws, probe_audio=bad_codec_probe)
    try:
        with pytest.raises(release.ReleaseError, match="ALAC"):
            release.publish(db, sid, force=True)
    finally:
        db.close()


def test_allow_missing_lyrics_and_manual_draft_cleared_on_commit(tmp_path):
    ws = PortableWorkspace(tmp_path)
    db = Database(ws, probe_audio=ffmpeg.probe_audio)
    try:
        sid = _add_ready_song(
            db,
            "missing - lyrics",
            lyrics_bytes=None,
            review_flags=(ReviewFlag.LYRICS_MISSING,),
        )
        # Draft validation may proceed without lyrics to check audio/pitch before review
        hashes, report = release.validate_draft(db, sid, allow_missing_lyrics=True)
        assert not report.has_hard_errors
        assert ReviewFlag.LYRICS_MISSING in report.review_flags
        assert len(hashes) == 2

        # Default validation and normal publish ALWAYS require valid lyrics
        with pytest.raises(release.ReleaseError, match="缺少同步歌词"):
            release.validate_draft(db, sid)
        with pytest.raises(release.ReleaseError, match="缺少同步歌词"):
            release.publish(db, sid, force=True)

        # Even with allow_missing_lyrics=True, bad audio is still hard-rejected
        db.probe_audio = lambda p: AudioProbeInfo(
            str(p), "wav", "wav", "adpcm_ms", 44100, 2, 1.0, p.stat().st_size
        )
        with pytest.raises(release.ReleaseError, match="adpcm_ms"):
            release.validate_draft(db, sid, allow_missing_lyrics=True)
        db.probe_audio = ffmpeg.probe_audio

        # If a lyrics artifact IS present, allow_missing_lyrics=True still rejects invalid LRC
        sid_bad_lrc = _add_ready_song(
            db,
            "invalid - lrc",
            fill=0.05,
            lyrics_bytes=b"plain text without timestamps",
        )
        with pytest.raises(release.ReleaseError, match="时间轴"):
            release.validate_draft(db, sid_bad_lrc, allow_missing_lyrics=True)

        # Pending review flags use GLOSSARY wording
        sid_flag = _add_ready_song(
            db,
            "review - song",
            fill=0.1,
            review_flags=(ReviewFlag.ASR_LYRICS_UNVERIFIED,),
        )
        with pytest.raises(release.ReleaseError, match="待校对.*发布"):
            release.publish(db, sid_flag)

        # Publishing clears manual_draft=False in SQLite
        sid_draft = _add_ready_song(db, "manual - draft", fill=0.2)
        with db.conn:
            db.update(sid_draft, manual_draft=True)
        assert db.conn.execute(
            "SELECT manual_draft FROM songs WHERE song_id=?", (sid_draft,)
        ).fetchone()[0] == 1
        release.publish(db, sid_draft)
        assert db.conn.execute(
            "SELECT manual_draft FROM songs WHERE song_id=?", (sid_draft,)
        ).fetchone()[0] == 0
    finally:
        db.close()


def test_abnormal_batches_skipped_preserved_and_warnings_clear_when_resolved(
    tmp_path, monkeypatch
):
    ws = PortableWorkspace(tmp_path)
    db = Database(ws, probe_audio=ffmpeg.probe_audio)
    try:
        sid_a = _add_ready_song(db, "alpha - song", fill=0.1)
        sid_b = _add_ready_song(db, "beta - song", fill=0.2)
        release.publish(db, sid_a)
        release.publish(db, sid_b)

        # 1. External modification inside B0001 -> B0001 skipped, new song goes to B0002
        lrc_a = next((ws.batch_dir("B0001") / sid_a).glob("*.lrc"))
        original_lrc = lrc_a.read_bytes()
        lrc_a.write_bytes(b"MANUAL USER EDIT")

        sid_c = _add_ready_song(db, "gamma - song", fill=0.3)
        release.publish(db, sid_c)
        assert db.song(sid_c).summary.published_batch_id == "B0002"
        assert lrc_a.read_bytes() == b"MANUAL USER EDIT"
        assert any("B0001" in msg for msg in db.batch_warnings)
        assert [b.batch_id for b in db.batches()] == ["B0002"]
        assert db.song(sid_a).summary.published_batch_id == "B0001"

        # Modified song_a and sibling song_b in abnormal B0001 cannot be overwritten or moved
        with pytest.raises(release.ReleaseError, match="外部修改"):
            release.publish(db, sid_a, force=True)
        with pytest.raises(release.ReleaseError, match="异常"):
            release.publish(db, sid_b, force=True)
        assert (ws.batch_dir("B0001") / sid_b).is_dir()

        # Healthy B0002 continues accepting subsequent releases while B0001 stays skipped
        sid_d = _add_ready_song(db, "delta - song", fill=0.4)
        release.publish(db, sid_d)
        assert db.song(sid_d).summary.published_batch_id == "B0002"

        # 2. Metadata cache avoids re-hashing unchanged files in healthy B0002
        calls: list[Path] = []
        real_digest = reconcile.digest

        def spy_digest(path: Path) -> str:
            calls.append(path)
            return real_digest(path)

        monkeypatch.setattr(reconcile, "digest", spy_digest)
        reconcile.reconcile_batches(db)
        # B0002 files were already cached on publish -> zero re-reads for B0002!
        assert not any("B0002" in str(p) for p in calls)
        monkeypatch.setattr(reconcile, "digest", real_digest)

        # 3. Restoring B0001 resolves the anomaly and clears db.batch_warnings
        lrc_a.write_bytes(original_lrc)
        reconcile.reconcile_batches(db)
        assert db.batch_warnings == ()
        assert [b.batch_id for b in db.batches()] == ["B0001", "B0002"]

        # 4. Missing batch directory on disk -> skipped with warning, next release skips B0002
        b2_dir = ws.batch_dir("B0002")
        backup_b2 = tmp_path / "moved_b2"
        b2_dir.rename(backup_b2)
        reconcile.reconcile_batches(db)
        assert any("B0002" in msg and "缺失" in msg for msg in db.batch_warnings)
        assert [b.batch_id for b in db.batches()] == ["B0001"]

        # Make B0001 healthy & full so a new song must skip missing B0002 and create B0003
        monkeypatch.setattr(shengyu, "SHENGYU_MAX_BATCH_SONGS", 2)
        sid_e = _add_ready_song(db, "epsilon - song", fill=0.5)
        release.publish(db, sid_e)
        assert db.song(sid_e).summary.published_batch_id == "B0003"
        assert not b2_dir.exists()

        # Restoring B0002 clears the warning
        backup_b2.rename(b2_dir)
        reconcile.reconcile_batches(db)
        assert db.batch_warnings == ()
    finally:
        db.close()


def test_reconcile_never_follows_links_and_skips_linked_batches(tmp_path, directory_link):
    ws = PortableWorkspace(tmp_path)
    db = Database(ws, probe_audio=ffmpeg.probe_audio)
    try:
        external = tmp_path / "external_secret"
        external.mkdir()
        sentinel = external / "keep.txt"
        sentinel.write_text("do-not-touch", encoding="utf8")

        b1 = ws.batch_dir("B0001")
        directory_link(b1, external)

        release.reconcile_startup(db)
        assert any("B0001" in msg and "链接" in msg for msg in db.batch_warnings)

        sid = _add_ready_song(db, "linked - skip", fill=0.15)
        release.publish(db, sid)
        assert db.song(sid).summary.published_batch_id == "B0002"
        assert reconcile.is_link(b1)
        assert sentinel.read_text(encoding="utf8") == "do-not-touch"
        assert list(external.iterdir()) == [sentinel]

        # A link placed inside a healthy batch also blocks that batch without following it
        inner_link = ws.batch_dir("B0002") / "linked_song"
        directory_link(inner_link, external)
        sid2 = _add_ready_song(db, "after - innerlink", fill=0.25)
        release.publish(db, sid2)
        assert db.song(sid2).summary.published_batch_id == "B0003"
        assert any("B0002" in msg and "链接" in msg for msg in db.batch_warnings)
        assert sentinel.read_text(encoding="utf8") == "do-not-touch"
    finally:
        db.close()


def test_db_size_mismatch_marks_batch_abnormal_and_skips_it(tmp_path):
    ws = PortableWorkspace(tmp_path)
    db = Database(ws, probe_audio=ffmpeg.probe_audio)
    try:
        sid1 = _add_ready_song(db, "size - mismatch", fill=0.1)
        release.publish(db, sid1)
        with db.conn:
            db.conn.execute("UPDATE batches SET size_bytes=1 WHERE song_id=?", (sid1,))
        sid2 = _add_ready_song(db, "next - song", fill=0.2)
        release.publish(db, sid2)
        assert db.song(sid2).summary.published_batch_id == "B0002"
        assert any("B0001" in msg and "体积" in msg for msg in db.batch_warnings)
    finally:
        db.close()


@pytest.mark.parametrize("lyrics", ["", "还没有时间轴", "[09:00.00]超出时长"])
def test_unfinished_lyrics_can_be_saved_but_never_forced_out(draft, lyrics):
    db, sid, target = draft
    saved = save_review(db, SaveReviewCommand("s", sid, lyrics, "omit", title="Edited"))
    assert saved.manual_draft and saved.title == "Edited" and saved.draft_pitch_action == "omit"
    assert ReviewFlag.LYRICS_MISSING in saved.review_flags
    assert detail(db, sid, "read").lyrics_text == lyrics
    with pytest.raises(release.ReleaseError):
        release.publish(db, sid, force=True)
    assert not target.exists()
    repaired = save_review(db, SaveReviewCommand("p", sid, "[00:00.00]fixed", "omit", True))
    assert not repaired.manual_draft and not repaired.review_flags
    assert next(target.glob("*.lrc")).read_bytes() == b"[00:00.00]fixed"


def test_stale_delete_request_preserves_manual_draft(draft):
    db, sid, _ = draft
    saved = save_review(db, SaveReviewCommand("save", sid, "[00:00.01]edited", "omit"))
    lyrics = Path(db.artifacts(sid)[R.LYRICS].path)
    with pytest.raises(release.ReleaseError, match="失败记录"):
        release.delete_song(db, sid)
    assert db.song(sid).summary == saved
    assert lyrics.read_bytes() == b"[00:00.01]edited"


def test_manual_save_never_writes_through_a_revision_link(draft, directory_link):
    db, sid, _ = draft
    ws = db.workspace
    local = ws.input_dir / "manual.lrc"
    local.write_bytes(b"[00:00.00]read-only")
    directory_link(ws.review_dir / sid / "2", ws.input_dir)
    before = db.song(sid)
    with pytest.raises(ValueError, match="链接|联接"):
        save_review(db, SaveReviewCommand("save", sid, "[00:00.01]edited"))
    assert local.read_bytes() == b"[00:00.00]read-only"
    assert db.song(sid) == before


def test_delete_song_removes_unpublished_failed_record_and_protects_published(tmp_path):
    ws = PortableWorkspace(tmp_path)
    db = Database(ws, probe_audio=ffmpeg.probe_audio)
    try:
        sid = _add_ready_song(db, "Band - Failed Song", fill=0.1)
        source = Path(db.song(sid).summary.source_path)
        vocals_dir = ws.vocals_dir / sid
        vocals_dir.mkdir(parents=True, exist_ok=True)
        (vocals_dir / "1.flac").write_bytes(b"temp")
        with db.conn:
            db.enqueue(sid)
            db.update(sid, draft_status="processing")
        with pytest.raises(release.ReleaseError, match="正在处理"):
            release.delete_song(db, sid)

        with db.conn:
            db.update(sid, draft_status="failed", hard_errors=("测试失败",))
        name = release.delete_song(db, sid)
        assert name == "Band - Failed Song"
        assert db.songs() == ()
        assert source.is_file()
        assert not (ws.review_dir / sid).exists()
        assert not vocals_dir.exists()

        # Published song (even if a later rerun failed) must never be deleted directly
        pub_sid = _add_ready_song(db, "Band - Published Song", fill=0.2)
        release.publish(db, pub_sid)
        with db.conn:
            db.update(pub_sid, draft_status="failed", hard_errors=("重跑失败",))
        with pytest.raises(release.ReleaseError, match="已发布"):
            release.delete_song(db, pub_sid)
        assert len(db.songs()) == 1
    finally:
        db.close()
