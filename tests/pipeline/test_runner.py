from collections import Counter
from concurrent.futures import CancelledError
from dataclasses import replace
from io import BytesIO
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from songforge.adapters import asr, ffmpeg, gpu, lrclib, pitch, separation
from songforge.domain import protocol as p
from songforge.domain.models import (
    AccompanimentFormat,
    LyricsSource,
    PitchMetrics,
    PitchNote,
    PitchSource,
    ReleasePolicy,
    ReviewFlag,
    SeparationProfile,
)
from songforge.domain.models import ArtifactRole as R
from songforge.domain.protocol import ResearchLyricsCommand, SaveReviewCommand, WorkerSettings
from songforge.domain.workspace import PortableWorkspace
from songforge.pipeline.review import detail, research_lyrics, save_review
from songforge.pipeline.runner import Runner
from songforge.pipeline.scanner import scan_inputs
from songforge.storage.db import Database, digest
from songforge.storage.release import ReleaseError, publish, reconcile_startup
from songforge.worker.server import Server

CONFIG = WorkerSettings(accompaniment_format=AccompanimentFormat.FLAC)
EDIT = "[00:00.05]人工校对"


@pytest.fixture
def fake_models(monkeypatch):
    calls = Counter()

    def split(source, model, vocals, backing, *args, **kwargs):
        calls["split"] += 1
        vocals.parent.mkdir(parents=True, exist_ok=True)
        for track in [vocals, backing]:
            sf.write(track, np.zeros(44100), 44100)
        return separation.Separation(vocals, backing, gpu.Device("cpu", None, "CPU"), 1.0, 1.0)

    def extract(*args, **kwargs):
        calls["pitch"] += 1
        notes = [PitchNote(0.01, 0.8, 64.0)]
        flags = (ReviewFlag.PITCH_UNSTABLE,) if calls["unstable"] else ()
        metrics = PitchMetrics(0.79, 0.79, 0.8, 0.85, 0.9, 1, "test", not flags)
        return pitch.PitchResult(notes, metrics, flags)

    def transcribe(*args, **kwargs):
        calls["asr"] += 1
        return asr.Transcription("[00:00.05]asr", gpu.Device("cpu", None, "CPU"))

    def lookup(meta):
        calls["lrclib"] += 1
        if calls["match"]:
            return lrclib.LyricsMatch(1, "[00:00.05]remote", "get", 0, 0.99, False)

    monkeypatch.setattr(Runner, "model", lambda self, spec: Path(spec.filename))
    monkeypatch.setattr(separation, "separate", split)
    monkeypatch.setattr(pitch, "extract_pitch", extract)
    monkeypatch.setattr(lrclib, "lookup_lyrics", lookup)
    monkeypatch.setattr(asr, "transcribe", transcribe)
    return calls


@pytest.fixture
def sample(tmp_path, fake_models):
    db = Database(PortableWorkspace(tmp_path), probe_audio=ffmpeg.probe_audio)
    ws = db.workspace
    src = ws.input_dir / "Band - Test.wav"
    sf.write(src, np.zeros(44100), 44100)
    src.with_suffix(".lrc").write_bytes(b"[00:00.00]local")
    sid = list(scan_inputs(db, []))[0].song_id
    try:
        yield db, sid, src, fake_models
    finally:
        db.close()


def test_batch_isolates_scan_and_processing_failures_across_restart(
    tmp_path, fake_models, monkeypatch
):
    """Real decoding and publication. Only the models and lyric lookup are stubbed."""
    monkeypatch.delenv("SONGFORGE_OFFLINE_MODELS_DIR", raising=False)
    ws = PortableWorkspace(tmp_path / "测试路径" / "练歌 素材")
    ws.ensure_directories()
    damaged = ws.input_dir / "01 损坏.mp3"
    damaged.write_bytes(b"broken media")
    long = ws.input_dir / "02 超长.flac"
    with sf.SoundFile(long, "w", samplerate=8000, channels=1) as f:
        silence = np.zeros(8000 * 30, dtype=np.float32)
        for _ in range(30):
            f.write(silence)
        f.write(silence[:1])  # one sample beyond 900 seconds
    sources = ["周杰伦 - 晴天_原唱", "测试歌手 - 夜曲_伴奏"]
    for n, name in enumerate(sources):
        sf.write(ws.input_dir / f"{name}.wav", np.full(44100, n / 10), 44100)
        (ws.input_dir / f"{name}.lrc").write_bytes(EDIT.encode("utf8"))
    before = {path: digest(path) for path in ws.input_dir.iterdir()}

    def run_commands(*commands):
        stream = BytesIO("".join(p.serialize_message(c) + "\n" for c in commands).encode())
        events = []
        assert Server(ws, events.append).serve(stream) == 0
        assert isinstance(events[-1], p.SnapshotEvent)
        return events

    failed = [damaged.stem, long.stem]
    normal = [name + "（原曲）" for name in sources]
    ids = [*failed, *normal]
    events = run_commands(
        p.ScanInputsCommand("scan", []),
        p.StartBatchCommand(
            "start",
            ids,
            accompaniment_format=AccompanimentFormat.FLAC,
            release_policy=ReleasePolicy.DIRECT_ALL,
        ),
    )
    assert not [e for e in events if e.type == "error" and e.code != "processing_failed"]
    # No warning changes here. A single running snapshot plus per-task events is sufficient.
    assert len([e for e in events if e.type == "snapshot" and e.active_task_id]) == 1
    assert {e.song_id for e in events if e.type == "task_progress"} == set(ids)
    assert events[-1].active_task_id is None
    scan = next(e for e in events if e.type == "snapshot" and e.songs)
    assert {s.song_id for s in scan.songs if s.draft_status == "failed"} == set(failed)
    records = {s.song_id: s for s in events[-1].songs}
    assert "无法解码" in records[failed[0]].hard_errors[0]
    assert "900 秒" in records[failed[1]].hard_errors[0]
    assert all(records[sid].draft_status == "failed" for sid in failed)
    assert all(records[sid].draft_status == "published" for sid in normal)
    assert {d.name for d in ws.batch_dir("B0001").iterdir()} == set(normal)
    for name, sid in zip(sources, normal, strict=True):
        directory = ws.batch_dir("B0001") / sid
        assert {f.name for f in directory.iterdir()} == {
            sid + ".wav",
            sid + "_伴奏.flac",
            sid + ".lrc",
            sid + ".reference.json",
        }
        assert (directory / (sid + ".lrc")).read_bytes() == EDIT.encode("utf8")
        assert digest(directory / (sid + ".wav")) == before[ws.input_dir / (name + ".wav")]
    retry = run_commands(p.RetryFailedCommand("retry", ids))
    assert {e.song_id for e in retry if e.type == "task_progress"} == set(failed)
    assert len([e for e in retry if e.type == "error" and e.code == "processing_failed"]) == 2
    db = Database(ws, readonly=True)
    try:
        counts = dict(db.conn.execute("SELECT song_id, count(*) FROM tasks GROUP BY song_id"))
        assert counts == {sid: 2 if sid in failed else 1 for sid in ids}
        assert all(db.song(sid).summary.hard_errors for sid in failed)
        assert db.batches()[0].song_count == 2
    finally:
        db.close()
    assert fake_models == {"split": 2, "pitch": 2}
    assert before == {path: digest(path) for path in ws.input_dir.iterdir()}


def test_scan_collision_dedup_exclusion(sample, tmp_path):
    db, sid, src, _ = sample
    other = tmp_path / "external" / src.name
    other.parent.mkdir()
    sf.write(other, np.ones(44100) * 0.5, 44100)
    (db.workspace.vocals_dir / "bad.wav").write_bytes(b"not audio")
    songs = list(scan_inputs(db, [str(tmp_path), str(other)]))
    assert len(songs) == 2 and len(db.songs()) == 2
    assert {s.song_id for s in songs} == {s.song_id for s in db.songs()}
    assert db.songs()[1].display_name.endswith("(v2)")
    assert db.song(sid).lrc_hash == digest(src.with_suffix(".lrc"))


@pytest.mark.parametrize("name", ["original.wav", "lyrics.lrc", "pitch.reference.json"])
def test_processing_refuses_to_overwrite_existing_revision_files(sample, name):
    db, sid, _, _ = sample
    folder = db.workspace.review_dir / sid / "1"
    folder.mkdir(parents=True)
    target = folder / name
    sentinel = db.workspace.input_dir / "sentinel.lrc"
    sentinel.write_bytes(b"[00:00.00]untouched")
    target.hardlink_to(sentinel)
    with pytest.raises(FileExistsError):
        Runner(db, CONFIG).run(sid)
    assert sentinel.read_bytes() == b"[00:00.00]untouched"
    assert not db.batches()


def test_vocal_folder_cannot_redirect_into_output(sample, directory_link):
    db, sid, _, _ = sample
    ws = db.workspace
    directory_link(ws.vocals_dir / sid, ws.output_dir)
    with pytest.raises(ValueError, match="链接|联接"):
        Runner(db, CONFIG).run(sid)
    assert not list(ws.output_dir.iterdir())


def test_cache_and_changed_lyrics_protect_input(sample):
    db, sid, src, calls = sample
    original = digest(src)
    runner = Runner(db, CONFIG)
    first = runner.run(sid)
    assert first.draft_status == "published" and first.published_original_sha256 == original
    assert runner.run(sid).published_revision == first.published_revision
    assert not list(db.workspace.archive_dir.iterdir())
    assert calls == {"split": 1, "pitch": 1}
    path = db.workspace.batch_dir("B0001") / first.display_name
    assert {p.suffix for p in path.iterdir()} == {".wav", ".flac", ".json", ".lrc"}
    assert next(path.glob("*.json")).read_bytes().startswith(b"[{")
    src.with_suffix(".lrc").write_bytes(b"[00:00.00]change")
    assert list(scan_inputs(db, []))[0].draft_status == "pending"
    runner.run(sid)
    assert next(path.glob("*.lrc")).read_bytes() == b"[00:00.00]change"
    assert calls == {"split": 1, "pitch": 1} and digest(src) == original
    Path(db.artifacts(sid)[R.VOCALS].path).write_bytes(b"corrupt")
    runner.run(sid)
    assert calls["split"] == 2
    Runner(db, replace(CONFIG, separation_profile=SeparationProfile.FAST_GPU)).run(sid)
    assert calls["split"] == 3


def test_asr_review_and_manual_omit_survive_rerun(sample):
    db, sid, src, calls = sample
    src.with_suffix(".lrc").unlink()
    calls["unstable"] = 1
    s = Runner(db, CONFIG).run(sid)
    assert s.draft_status == "review" and s.lyrics_source == LyricsSource.LOCAL_ASR
    assert calls["lrclib"] == calls["asr"] == 1 and not db.batches()
    assert set(s.review_flags) == {ReviewFlag.ASR_LYRICS_UNVERIFIED, ReviewFlag.PITCH_UNSTABLE}
    assert detail(db, sid, "d").lyrics_text.endswith("asr")
    with pytest.raises(ReleaseError):
        publish(db, sid)
    with pytest.raises(ValueError):
        save_review(db, SaveReviewCommand("s", sid, "broken", "omit", True, True))
    assert not db.song(sid).summary.manual_pitch_locked
    save_review(db, SaveReviewCommand("s", sid, EDIT, "omit", True))
    src.with_suffix(".lrc").write_bytes(b"[00:00.00]external change")
    list(scan_inputs(db, []))
    changed = replace(CONFIG, separation_profile=SeparationProfile.FAST_GPU)
    s = Runner(db, changed).run(sid)
    assert calls["split"] == 2
    assert s.manual_pitch_locked and s.manual_lyrics_locked and not s.review_flags
    assert s.pitch_source == PitchSource.OMITTED_BY_USER and R.PITCH_REFERENCE not in db.artifacts(
        sid
    )
    assert calls["pitch"] == calls["asr"] == calls["lrclib"] == 1
    assert detail(db, sid, "d").lyrics_text == EDIT
    assert not list(db.workspace.output_dir.rglob("*.json"))
    assert len(list(db.workspace.output_dir.rglob("*.*"))) == 3
    calls["match"] = 1
    candidate = research_lyrics(db, ResearchLyricsCommand("r", sid, "Artist", "New title"))
    assert candidate.lyrics_text.endswith("remote")
    assert db.song(sid).safe_stem == sid
    assert candidate.title == "New title"
    assert detail(db, sid, "d").lyrics_text == EDIT
    # The initial safe stem remains reserved even after a metadata correction.
    assert sid in db.stems()
    save_review(
        db,
        SaveReviewCommand(
            "publish",
            sid,
            EDIT,
            "omit",
            True,
            artist=candidate.artist,
            title=candidate.title,
        ),
    )
    target = db.workspace.batch_dir("B0001") / sid
    assert (target / "Artist - New title.lrc").read_text(encoding="utf8") == EDIT
    assert not list(target.glob("*.json"))
    assert list(scan_inputs(db, []))[0].song_id == sid


@pytest.mark.parametrize("direct", [True, False])
def test_forced_export_keeps_flags_and_only_releases_confirmed_pitch(sample, direct):
    db, sid, src, calls = sample
    calls["unstable"] = 1
    config = replace(CONFIG, release_policy=ReleasePolicy.DIRECT_ALL) if direct else CONFIG
    Runner(db, config).run(sid)
    if not direct:
        publish(db, sid, force=True)
    s = db.song(sid).summary
    assert s.forced_publish and s.review_flags == (ReviewFlag.PITCH_UNSTABLE,)
    assert R.PITCH_REFERENCE in db.artifacts(sid)
    assert not list(db.workspace.output_dir.rglob("*.json"))
    save_review(db, SaveReviewCommand("save", sid, pitch_action="keep", publish_now=True))
    assert list(db.workspace.output_dir.rglob("*.json"))
    Runner(db, CONFIG).run(sid)
    assert calls["pitch"] == 1 and db.artifacts(sid)[R.PITCH_REFERENCE].manual_locked
    Path(db.artifacts(sid)[R.LYRICS].path).write_bytes(b"bad")
    with pytest.raises(ReleaseError):
        publish(db, sid, force=True)
    src.write_bytes(b"replaced")
    with pytest.raises(ValueError):
        Runner(db, config).run(sid)
    assert db.song(sid).summary.hard_errors
    with pytest.raises(ReleaseError):
        publish(db, sid, force=True)


def test_cancel_reopen_resume_from_last_verified_stage(sample):
    db, sid, src, calls = sample

    def progress(task, song, stage, pct, message):
        if stage == "lyrics":
            raise CancelledError()

    with pytest.raises(CancelledError):
        Runner(db, CONFIG, progress=progress).run(sid)
    assert tuple(db.conn.execute("SELECT status,last_verified_stage FROM tasks").fetchone()) == (
        "cancelled",
        "separation",
    )
    db.close()
    reopened = Database(db.workspace, probe_audio=ffmpeg.probe_audio)
    try:
        reconcile_startup(reopened)
        src.with_suffix(".lrc").unlink()
        calls["match"] = 1
        s = Runner(reopened, CONFIG).run(sid)
        assert calls["split"] == 1 and calls["asr"] == 0
        assert s.lyrics_source == LyricsSource.LRCLIB and s.draft_status == "published"
    finally:
        reopened.close()


def test_start_scans_late_input_and_skips_unavailable_history(sample):
    db, sid, _, calls = sample
    ws = db.workspace
    Runner(db, CONFIG).run(sid)
    # Model a detached external drive without changing the input recording.
    with db.conn:
        db.update(sid, source_path=str(ws.root / "offline.wav"))
    late = ws.input_dir / "late.wav"
    sf.write(late, np.full(44100, 0.1), 44100)
    late.with_suffix(".lrc").write_bytes(b"[00:00.00]late")
    events = []
    server = Server(ws, events.append)
    server.settings = CONFIG
    server.models = ()
    server._execute(
        db,
        server.control.submit(),
        p.StartBatchCommand(
            "go",
            separation_profile=SeparationProfile.FAST_GPU,
            accompaniment_format=AccompanimentFormat.FLAC,
        ),
    )
    assert db.song("late").summary.draft_status == "published"
    assert calls["split"] == 2
    assert db.song(sid).summary.draft_status == "published"
    assert db.song(sid).summary.published_revision == 1
    assert db.conn.execute("SELECT count(*) FROM tasks WHERE song_id=?", (sid,)).fetchone()[0] == 1


def test_lookup_is_read_only_on_miss_and_cancellation(sample):
    db, sid, _, calls = sample
    Runner(db, CONFIG).run(sid)
    before = db.song(sid)
    cmd = ResearchLyricsCommand("r", sid, "Changed", "Changed")
    with pytest.raises(ValueError, match="未找到"):
        research_lyrics(db, cmd)
    assert db.song(sid) == before
    calls["match"] = 1

    def cancel_after_lookup():
        if calls["lrclib"] == 2:
            raise CancelledError()

    with pytest.raises(CancelledError):
        research_lyrics(db, cmd, check=cancel_after_lookup)
    assert db.song(sid) == before


def test_forced_single_release_respects_draft_omission_and_keeps_review(sample):
    db, sid, _, _ = sample
    Runner(db, CONFIG).run(sid)
    save_review(db, SaveReviewCommand("s", sid, EDIT, "omit"))
    assert R.PITCH_REFERENCE in db.artifacts(sid)
    publish(db, sid, force=True)
    assert not list(db.workspace.output_dir.rglob("*.json"))
    assert db.song(sid).summary.review_flags == (ReviewFlag.MANUAL_DRAFT,)
    save_review(db, SaveReviewCommand("confirm", sid, EDIT, "keep", True))
    assert list(db.workspace.output_dir.rglob("*.json"))
    assert not db.song(sid).summary.review_flags


def test_history_missing_external_source_and_empty_input_are_left_alone(tmp_path, fake_models):
    ws = PortableWorkspace(tmp_path / "app")
    db = Database(ws, probe_audio=ffmpeg.probe_audio)
    try:
        src = tmp_path / "external.wav"
        sf.write(src, np.zeros(44100), 44100)
        src.with_suffix(".lrc").write_bytes(b"[00:00.00]line")
        sid = next(scan_inputs(db, [src])).song_id
        Runner(db, CONFIG).run(sid)
        with db.conn:
            db.update(sid, source_path=str(tmp_path / "unavailable.wav"))
        before = db.song(sid)
        server = Server(ws, lambda _: None)
        server.settings, server.models = CONFIG, ()
        server._execute(db, server.control.submit(), p.StartBatchCommand("empty"))
        assert db.song(sid) == before
        assert db.conn.execute("SELECT count(*) FROM tasks").fetchone()[0] == 1
    finally:
        db.close()


@pytest.mark.parametrize("force", [False, True])
def test_manual_draft_requires_single_song_release_even_after_restart(sample, force):
    db, sid, _, calls = sample
    calls["unstable"] = 1
    Runner(db, CONFIG).run(sid)
    before = db.song(sid)
    cmd = SaveReviewCommand(
        "s",
        sid,
        EDIT,
        "keep",
        title="My revision",
        expected_revision=before.revision,
    )
    draft = save_review(db, cmd)
    assert draft.manual_draft and draft.draft_status == "review"
    assert ReviewFlag.PITCH_UNSTABLE in draft.review_flags and not draft.manual_pitch_locked
    assert draft.title == "My revision"
    with pytest.raises(ReleaseError, match="已更新"):
        save_review(db, cmd)
    db.close()
    db = Database(db.workspace, probe_audio=ffmpeg.probe_audio)
    try:
        reconcile_startup(db)
        direct = replace(CONFIG, release_policy=ReleasePolicy.DIRECT_ALL)
        assert Runner(db, direct).run(sid) == draft
        server = Server(db.workspace, lambda _: None)
        server.settings, server.models = direct, ()
        server._execute(
            db,
            server.control.submit(),
            p.StartBatchCommand(
                "all",
                release_policy=ReleasePolicy.DIRECT_ALL,
            ),
        )
        assert not db.batches() and detail(db, sid, "d").lyrics_text == EDIT
        if force:
            server._execute(db, server.control.submit(), p.ForceExportCommand("f", sid))
        else:
            save_review(db, SaveReviewCommand("approve", sid, EDIT, "keep", True))
        final = db.song(sid).summary
        assert final.draft_status == "published" and not final.manual_draft
        assert bool(final.review_flags) == force and final.forced_publish == force
        assert bool(list(db.workspace.output_dir.rglob("*.json"))) != force
    finally:
        db.close()


@pytest.mark.parametrize("fail_model", [True, False])
def test_missing_lyrics_can_be_repaired_without_rerunning_inference(
    tmp_path,
    fake_models,
    monkeypatch,
    fail_model,
):
    from songforge.adapters.models import ModelError

    db = Database(PortableWorkspace(tmp_path), probe_audio=ffmpeg.probe_audio)
    try:
        source = tmp_path / "missing.wav"
        sf.write(source, np.zeros(44100), 44100)
        sid = next(scan_inputs(db, [source])).song_id
        if fail_model:

            def missing_model(self, spec):
                if spec.role == "asr":
                    raise ModelError("离线")
                return Path(spec.filename)

            monkeypatch.setattr(Runner, "model", missing_model)
        else:
            monkeypatch.setattr(asr, "transcribe", lambda *a, **kw: asr._lrc([], 1))
        direct = replace(CONFIG, release_policy=ReleasePolicy.DIRECT_ALL)
        s = Runner(db, direct).run(sid)
        assert s.draft_status == "review" and not s.hard_errors
        assert ReviewFlag.LYRICS_MISSING in s.review_flags and s.pitch_state == "done"
        with pytest.raises(ReleaseError):
            publish(db, sid, force=True)
        assert not db.batches()
        repaired = save_review(db, SaveReviewCommand("manual", sid, EDIT, "keep", True))
        assert repaired.draft_status == "published"
        assert fake_models["split"] == fake_models["pitch"] == 1
    finally:
        db.close()
