"""Tests for the versioned JSONL worker IPC protocol."""

from __future__ import annotations

import pytest

from songforge.domain.models import (
    AccompanimentFormat,
    BatchSummary,
    LyricsSource,
    PitchSource,
    ReleasePolicy,
    ReviewFlag,
    SeparationProfile,
    SongDraftStatus,
    SongSummary,
)
from songforge.domain.protocol import (
    PROTOCOL_VERSION,
    AuditionReadyEvent,
    CloseAuditionCommand,
    DeleteSongCommand,
    DiagnosticsExportedEvent,
    ExportDiagnosticsCommand,
    GetReviewDetailCommand,
    GpuOption,
    ModelProgressEvent,
    PrepareAuditionCommand,
    ProtocolError,
    ReviewDetailEvent,
    ReviewSavedEvent,
    SaveReviewCommand,
    ShutdownCommand,
    SnapshotEvent,
    StartBatchCommand,
    TaskProgressEvent,
    UpdateSettingsCommand,
    WorkerSettings,
    deserialize_command,
    deserialize_event,
    serialize_message,
)


def test_command_roundtrip_preserves_version_and_enums() -> None:
    cmd = StartBatchCommand(
        request_id="req-1",
        song_ids=["s1", "s2"],
        separation_profile=SeparationProfile.ROCK_QUALITY,
        accompaniment_format=AccompanimentFormat.MP3_320,
        release_policy=ReleasePolicy.STAGING_DEFAULT,
    )
    line = serialize_message(cmd)
    assert "\n" not in line
    restored = deserialize_command(line)
    assert isinstance(restored, StartBatchCommand)
    assert restored.schema_version == PROTOCOL_VERSION
    assert restored == cmd


def test_save_review_command_roundtrip() -> None:
    cmd = SaveReviewCommand(
        request_id="req-2",
        song_id="song-1",
        lyrics_text="[00:01.00]It's my life",
        pitch_action="omit",
        publish_now=True,
        force_publish=False,
        artist="测试",
        title="测试歌名",
        expected_revision=2,
    )
    restored = deserialize_command(serialize_message(cmd))
    assert restored == cmd


def test_snapshot_and_progress_event_roundtrip() -> None:
    song = SongSummary(
        song_id="song-1",
        display_name="Bon Jovi - It's My Life",
        artist="Bon Jovi",
        title="It's My Life",
        source_path="E:/Media/Bon Jovi - It's My Life.mp3",
        input_sha256="abc123",
        draft_status=SongDraftStatus.REVIEW,
        lyrics_source=LyricsSource.LOCAL_ASR,
        pitch_source=PitchSource.AUTO_F0,
        review_flags=(ReviewFlag.ASR_LYRICS_UNVERIFIED,),
        progress_pct=100,
        manual_draft=True,
        draft_pitch_action="omit",
        status_message_zh="AI 歌词待校对",
    )
    batch = BatchSummary(
        batch_id="B0001",
        folder_path="F:/SongForge/Output/B0001",
        song_count=1,
        total_bytes=19_200_000,
        song_ids=("song-1",),
    )
    event = SnapshotEvent(
        songs=(song,),
        batches=(batch,),
        active_task_id="task-1",
        overall_progress_pct=50,
        gpus=(GpuOption("RX 9070 XT", 16 * 1024**3, True),),
        batch_warnings=("批次 B0001 有未登记内容",),
    )
    restored = deserialize_event(serialize_message(event))
    assert restored == event

    progress = TaskProgressEvent(
        task_id="task-1",
        song_id="song-1",
        stage="separation",
        progress_pct=42,
        message_zh="正在分离 Bon Jovi - It's My Life 人声",
    )
    assert deserialize_event(serialize_message(progress)) == progress


def test_review_detail_and_settings_and_shutdown_roundtrip() -> None:
    req = GetReviewDetailCommand(request_id="req-3", song_id="song-1")
    assert deserialize_command(serialize_message(req)) == req

    upd = UpdateSettingsCommand(
        request_id="req-4",
        settings=WorkerSettings(
            separation_profile=SeparationProfile.FAST_GPU,
            accompaniment_format=AccompanimentFormat.FLAC,
            release_policy=ReleasePolicy.DIRECT_ALL,
            proxy_url="http://127.0.0.1:7897",
        ),
    )
    assert deserialize_command(serialize_message(upd)) == upd

    shut = ShutdownCommand(request_id="req-5")
    assert deserialize_command(serialize_message(shut)) == shut

    diag_cmd = ExportDiagnosticsCommand(request_id="req-6")
    assert deserialize_command(serialize_message(diag_cmd)) == diag_cmd

    diag_ev = DiagnosticsExportedEvent(
        request_id="req-6",
        file_path="F:/SongForge/Logs/diagnostics-20261223.txt",
        message_zh="脱敏诊断报告已导出",
    )
    assert deserialize_event(serialize_message(diag_ev)) == diag_ev

    detail = ReviewDetailEvent(
        request_id="req-3",
        song_id="song-1",
        artist="Linkin Park",
        title="In the End",
        lyrics_text="[00:17.43]It starts with one",
        pitch_summary_zh="共 268 段音符，活跃覆盖 51.4%，八度跳变 0.0%",
        vocals_path="F:/SongForge/Vocals/song-1/rev1.flac",
        original_path="E:/Media/Linkin Park - In the End.mp3",
        review_dir="F:/SongForge/Review/song-1",
        accompaniment_path="F:/SongForge/Review/song-1/1/backing.mp3",
    )
    assert deserialize_event(serialize_message(detail)) == detail


def test_rejects_unknown_schema_version_or_message_type() -> None:
    with pytest.raises(ProtocolError):
        deserialize_command('{"schema_version":"9.9","type":"pause"}')
    with pytest.raises(ProtocolError):
        deserialize_event('{"schema_version":"1.1","type":"mystery_event"}')
    with pytest.raises(ProtocolError):
        deserialize_command(
            '{"schema_version":"1.1","type":"save_review","song_id":"x",'
            '"request_id":"r","force_publish":"false"}'
        )


def test_audition_review_and_model_messages():
    for command in (
        PrepareAuditionCommand("p", "song", 44100, 1),
        CloseAuditionCommand("p"),
        DeleteSongCommand("d", "song"),
    ):
        assert deserialize_command(serialize_message(command)) == command
    for event in (
        ModelProgressEvent("m", "model", 25, "正在下载"),
        ReviewSavedEvent("r", "song"),
        AuditionReadyEvent("p", "vocals", "Work/track.pcm"),
    ):
        assert deserialize_event(serialize_message(event)) == event
