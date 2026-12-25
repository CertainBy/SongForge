"""Versioned JSONL IPC protocol between the PySide6 UI and isolated Worker process."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Any, Literal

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

PROTOCOL_VERSION = "1.1"


class ProtocolError(ValueError):
    """Raised when a JSONL command or event violates the frozen protocol contract."""


@dataclass(frozen=True, slots=True)
class WorkerSettings:
    """User-configurable runtime preferences persisted by Worker in Config/config.json."""

    separation_profile: SeparationProfile = SeparationProfile.ROCK_QUALITY
    accompaniment_format: AccompanimentFormat = AccompanimentFormat.MP3_320
    release_policy: ReleasePolicy = ReleasePolicy.STAGING_DEFAULT
    model_mirror_url: str = "https://hf-mirror.com"
    proxy_url: str = ""
    preferred_gpu: str = ""
    force_cpu: bool = False


# ---------------------------------------------------------------------------
# Commands (UI -> Worker)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ScanInputsCommand:
    request_id: str
    paths: list[str]
    schema_version: str = PROTOCOL_VERSION
    type: Literal["scan_inputs"] = "scan_inputs"


@dataclass(frozen=True, slots=True)
class StartBatchCommand:
    request_id: str
    song_ids: list[str] | None = None
    separation_profile: SeparationProfile = SeparationProfile.ROCK_QUALITY
    accompaniment_format: AccompanimentFormat = AccompanimentFormat.MP3_320
    release_policy: ReleasePolicy = ReleasePolicy.STAGING_DEFAULT
    schema_version: str = PROTOCOL_VERSION
    type: Literal["start_batch"] = "start_batch"


@dataclass(frozen=True, slots=True)
class PauseCommand:
    request_id: str
    schema_version: str = PROTOCOL_VERSION
    type: Literal["pause"] = "pause"


@dataclass(frozen=True, slots=True)
class ResumeCommand:
    request_id: str
    schema_version: str = PROTOCOL_VERSION
    type: Literal["resume"] = "resume"


@dataclass(frozen=True, slots=True)
class CancelCommand:
    request_id: str
    song_id: str | None = None
    schema_version: str = PROTOCOL_VERSION
    type: Literal["cancel"] = "cancel"


@dataclass(frozen=True, slots=True)
class RetryFailedCommand:
    request_id: str
    song_ids: list[str] | None = None
    schema_version: str = PROTOCOL_VERSION
    type: Literal["retry_failed"] = "retry_failed"


@dataclass(frozen=True, slots=True)
class DeleteSongCommand:
    request_id: str
    song_id: str
    schema_version: str = PROTOCOL_VERSION
    type: Literal["delete_song"] = "delete_song"


@dataclass(frozen=True, slots=True)
class GetReviewDetailCommand:
    request_id: str
    song_id: str
    schema_version: str = PROTOCOL_VERSION
    type: Literal["get_review_detail"] = "get_review_detail"


@dataclass(frozen=True, slots=True)
class PrepareAuditionCommand:
    request_id: str
    song_id: str
    sample_rate: int
    revision: int
    schema_version: str = PROTOCOL_VERSION
    type: Literal["prepare_audition"] = "prepare_audition"


@dataclass(frozen=True, slots=True)
class CloseAuditionCommand:
    request_id: str
    schema_version: str = PROTOCOL_VERSION
    type: Literal["close_audition"] = "close_audition"


@dataclass(frozen=True, slots=True)
class ResearchLyricsCommand:
    request_id: str
    song_id: str
    artist: str
    title: str
    schema_version: str = PROTOCOL_VERSION
    type: Literal["research_lyrics"] = "research_lyrics"


@dataclass(frozen=True, slots=True)
class SaveReviewCommand:
    request_id: str
    song_id: str
    lyrics_text: str | None = None
    pitch_action: Literal["keep", "omit", "unchanged"] = "unchanged"
    publish_now: bool = False
    force_publish: bool = False
    artist: str | None = None
    title: str | None = None
    expected_revision: int | None = None
    schema_version: str = PROTOCOL_VERSION
    type: Literal["save_review"] = "save_review"


@dataclass(frozen=True, slots=True)
class ForceExportCommand:
    request_id: str
    song_id: str
    schema_version: str = PROTOCOL_VERSION
    type: Literal["force_export"] = "force_export"


@dataclass(frozen=True, slots=True)
class CheckModelsCommand:
    request_id: str
    schema_version: str = PROTOCOL_VERSION
    type: Literal["check_models"] = "check_models"


@dataclass(frozen=True, slots=True)
class DownloadModelCommand:
    request_id: str
    model_id: str
    source: Literal["auto", "mirror", "proxy", "local"] = "auto"
    local_path: str | None = None
    proxy_url: str | None = None
    schema_version: str = PROTOCOL_VERSION
    type: Literal["download_model"] = "download_model"


@dataclass(frozen=True, slots=True)
class UpdateSettingsCommand:
    request_id: str
    settings: WorkerSettings
    schema_version: str = PROTOCOL_VERSION
    type: Literal["update_settings"] = "update_settings"


@dataclass(frozen=True, slots=True)
class ExportDiagnosticsCommand:
    request_id: str
    schema_version: str = PROTOCOL_VERSION
    type: Literal["export_diagnostics"] = "export_diagnostics"


@dataclass(frozen=True, slots=True)
class ShutdownCommand:
    request_id: str
    schema_version: str = PROTOCOL_VERSION
    type: Literal["shutdown"] = "shutdown"


WorkerCommand = (
    ScanInputsCommand
    | StartBatchCommand
    | PauseCommand
    | ResumeCommand
    | CancelCommand
    | RetryFailedCommand
    | DeleteSongCommand
    | GetReviewDetailCommand
    | PrepareAuditionCommand
    | CloseAuditionCommand
    | ResearchLyricsCommand
    | SaveReviewCommand
    | ForceExportCommand
    | CheckModelsCommand
    | DownloadModelCommand
    | UpdateSettingsCommand
    | ExportDiagnosticsCommand
    | ShutdownCommand
)


# ---------------------------------------------------------------------------
# Events (Worker -> UI)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ModelStatusItem:
    model_id: str
    role: str
    installed: bool
    verified_sha256: bool
    size_bytes: int = 0
    local_path: str = ""
    message_zh: str = ""


@dataclass(frozen=True, slots=True)
class GpuOption:
    name: str
    dedicated_bytes: int | None
    is_discrete: bool


@dataclass(frozen=True, slots=True)
class SnapshotEvent:
    songs: tuple[SongSummary, ...]
    batches: tuple[BatchSummary, ...]
    active_task_id: str | None = None
    overall_progress_pct: int = 0
    models: tuple[ModelStatusItem, ...] = ()
    settings: WorkerSettings | None = None
    gpus: tuple[GpuOption, ...] = ()
    batch_warnings: tuple[str, ...] = ()
    schema_version: str = PROTOCOL_VERSION
    type: Literal["snapshot"] = "snapshot"


@dataclass(frozen=True, slots=True)
class ModelProgressEvent:
    request_id: str
    model_id: str
    progress_pct: int
    message_zh: str
    schema_version: str = PROTOCOL_VERSION
    type: Literal["model_progress"] = "model_progress"


@dataclass(frozen=True, slots=True)
class AuditionReadyEvent:
    request_id: str
    track: str
    pcm_path: str
    schema_version: str = PROTOCOL_VERSION
    type: Literal["audition_ready"] = "audition_ready"


@dataclass(frozen=True, slots=True)
class ReviewSavedEvent:
    request_id: str
    song_id: str
    schema_version: str = PROTOCOL_VERSION
    type: Literal["review_saved"] = "review_saved"


@dataclass(frozen=True, slots=True)
class TaskProgressEvent:
    task_id: str
    song_id: str
    stage: str
    progress_pct: int
    message_zh: str
    schema_version: str = PROTOCOL_VERSION
    type: Literal["task_progress"] = "task_progress"


@dataclass(frozen=True, slots=True)
class SongUpdatedEvent:
    song: SongSummary
    schema_version: str = PROTOCOL_VERSION
    type: Literal["song_updated"] = "song_updated"


@dataclass(frozen=True, slots=True)
class ReviewDetailEvent:
    request_id: str
    song_id: str
    artist: str
    title: str
    lyrics_text: str
    pitch_summary_zh: str
    vocals_path: str | None = None
    original_path: str | None = None
    review_dir: str | None = None
    accompaniment_path: str | None = None
    revision: int | None = None
    schema_version: str = PROTOCOL_VERSION
    type: Literal["review_detail"] = "review_detail"


@dataclass(frozen=True, slots=True)
class BatchUpdatedEvent:
    batches: tuple[BatchSummary, ...]
    schema_version: str = PROTOCOL_VERSION
    type: Literal["batch_updated"] = "batch_updated"


@dataclass(frozen=True, slots=True)
class ModelStatusEvent:
    models: tuple[ModelStatusItem, ...]
    schema_version: str = PROTOCOL_VERSION
    type: Literal["model_status"] = "model_status"


@dataclass(frozen=True, slots=True)
class LogEvent:
    level: Literal["info", "warning", "error"]
    message_zh: str
    song_id: str | None = None
    schema_version: str = PROTOCOL_VERSION
    type: Literal["log"] = "log"


@dataclass(frozen=True, slots=True)
class DiagnosticsExportedEvent:
    request_id: str
    file_path: str
    message_zh: str
    schema_version: str = PROTOCOL_VERSION
    type: Literal["diagnostics_exported"] = "diagnostics_exported"


@dataclass(frozen=True, slots=True)
class ErrorEvent:
    code: str
    message_zh: str
    recoverable: bool = True
    action_hint_zh: str = ""
    request_id: str | None = None
    saved_revision: int | None = None
    schema_version: str = PROTOCOL_VERSION
    type: Literal["error"] = "error"


WorkerEvent = (
    SnapshotEvent
    | ModelProgressEvent
    | AuditionReadyEvent
    | ReviewSavedEvent
    | TaskProgressEvent
    | SongUpdatedEvent
    | ReviewDetailEvent
    | BatchUpdatedEvent
    | ModelStatusEvent
    | LogEvent
    | DiagnosticsExportedEvent
    | ErrorEvent
)


# ---------------------------------------------------------------------------
# Serialization / Deserialization
# ---------------------------------------------------------------------------


def _enum_friendly(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _enum_friendly(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_enum_friendly(v) for v in value]
    if hasattr(value, "value"):
        return value.value
    return value


def serialize_message(message: WorkerCommand | WorkerEvent) -> str:
    """Serialize a typed command or event into a single-line JSONL string."""
    payload = _enum_friendly(asdict(message))
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _parse_envelope(line: str) -> dict[str, Any]:
    try:
        data = json.loads(line)
    except json.JSONDecodeError as exc:
        raise ProtocolError(f"无法解析 JSONL 消息: {exc}") from exc
    if not isinstance(data, dict):
        raise ProtocolError("JSONL 消息顶层必须为对象")
    version = data.get("schema_version")
    if version != PROTOCOL_VERSION:
        raise ProtocolError(f"不支持的协议版本: {version!r}，期望 {PROTOCOL_VERSION!r}")
    if not isinstance(data.get("type"), str):
        raise ProtocolError("消息缺少字符串类型的 type 字段")
    return data


def _parse_settings(data: dict[str, Any]) -> WorkerSettings:
    return WorkerSettings(
        separation_profile=SeparationProfile(
            data.get("separation_profile", SeparationProfile.ROCK_QUALITY)
        ),
        accompaniment_format=AccompanimentFormat(
            data.get("accompaniment_format", AccompanimentFormat.MP3_320)
        ),
        release_policy=ReleasePolicy(
            data.get("release_policy", ReleasePolicy.STAGING_DEFAULT)
        ),
        model_mirror_url=str(data.get("model_mirror_url", "https://hf-mirror.com")),
        proxy_url=str(data.get("proxy_url", "")),
        preferred_gpu=str(data.get("preferred_gpu", "")),
        force_cpu=bool(data.get("force_cpu", False)),
    )


def _parse_song_summary(data: dict[str, Any]) -> SongSummary:
    return SongSummary(
        song_id=data["song_id"],
        display_name=data["display_name"],
        artist=data["artist"],
        title=data["title"],
        source_path=data["source_path"],
        input_sha256=data["input_sha256"],
        draft_status=SongDraftStatus(data["draft_status"]),
        published_revision=data.get("published_revision"),
        published_batch_id=data.get("published_batch_id"),
        published_original_sha256=data.get("published_original_sha256"),
        separation_state=data.get("separation_state", "pending"),
        lyrics_state=data.get("lyrics_state", "pending"),
        lyrics_source=LyricsSource(data.get("lyrics_source", "none")),
        pitch_state=data.get("pitch_state", "pending"),
        pitch_source=PitchSource(data.get("pitch_source", "none")),
        review_flags=tuple(ReviewFlag(flag) for flag in data.get("review_flags", ())),
        hard_errors=tuple(data.get("hard_errors", ())),
        manual_lyrics_locked=bool(data.get("manual_lyrics_locked", False)),
        manual_pitch_locked=bool(data.get("manual_pitch_locked", False)),
        manual_draft=bool(data.get("manual_draft", False)),
        draft_pitch_action=data.get("draft_pitch_action", "unchanged"),
        forced_publish=bool(data.get("forced_publish", False)),
        progress_pct=int(data.get("progress_pct", 0)),
        status_message_zh=str(data.get("status_message_zh", "")),
    )


def _parse_batch_summary(data: dict[str, Any]) -> BatchSummary:
    return BatchSummary(
        batch_id=data["batch_id"],
        folder_path=data["folder_path"],
        song_count=int(data["song_count"]),
        total_bytes=int(data["total_bytes"]),
        song_ids=tuple(data.get("song_ids", ())),
    )


def _parse_model_item(data: dict[str, Any]) -> ModelStatusItem:
    return ModelStatusItem(
        model_id=data["model_id"],
        role=data["role"],
        installed=bool(data["installed"]),
        verified_sha256=bool(data["verified_sha256"]),
        size_bytes=int(data.get("size_bytes", 0)),
        local_path=str(data.get("local_path", "")),
        message_zh=str(data.get("message_zh", "")),
    )


def deserialize_command(line: str) -> WorkerCommand:
    data = _parse_envelope(line)
    msg_type = data["type"]
    try:
        if msg_type == "scan_inputs":
            return ScanInputsCommand(request_id=data["request_id"], paths=list(data["paths"]))
        if msg_type == "start_batch":
            return StartBatchCommand(
                request_id=data["request_id"],
                song_ids=list(data["song_ids"]) if data.get("song_ids") is not None else None,
                separation_profile=SeparationProfile(
                    data.get("separation_profile", SeparationProfile.ROCK_QUALITY)
                ),
                accompaniment_format=AccompanimentFormat(
                    data.get("accompaniment_format", AccompanimentFormat.MP3_320)
                ),
                release_policy=ReleasePolicy(
                    data.get("release_policy", ReleasePolicy.STAGING_DEFAULT)
                ),
            )
        if msg_type == "pause":
            return PauseCommand(request_id=data["request_id"])
        if msg_type == "resume":
            return ResumeCommand(request_id=data["request_id"])
        if msg_type == "cancel":
            return CancelCommand(request_id=data["request_id"], song_id=data.get("song_id"))
        if msg_type == "retry_failed":
            return RetryFailedCommand(
                request_id=data["request_id"],
                song_ids=list(data["song_ids"]) if data.get("song_ids") is not None else None,
            )
        if msg_type == "delete_song":
            return DeleteSongCommand(request_id=data["request_id"], song_id=data["song_id"])
        if msg_type == "get_review_detail":
            return GetReviewDetailCommand(request_id=data["request_id"], song_id=data["song_id"])
        if msg_type == "prepare_audition":
            return PrepareAuditionCommand(
                data["request_id"], data["song_id"], int(data["sample_rate"]), int(data["revision"])
            )
        if msg_type == "close_audition":
            return CloseAuditionCommand(data["request_id"])
        if msg_type == "research_lyrics":
            return ResearchLyricsCommand(
                request_id=data["request_id"],
                song_id=data["song_id"],
                artist=data["artist"],
                title=data["title"],
            )
        if msg_type == "save_review":
            for field in ("publish_now", "force_publish"):
                if not isinstance(data.get(field, False), bool):
                    raise ProtocolError(f"发布选项 {field} 必须为布尔值")
            return SaveReviewCommand(
                request_id=data["request_id"],
                song_id=data["song_id"],
                lyrics_text=data.get("lyrics_text"),
                pitch_action=data.get("pitch_action", "unchanged"),
                publish_now=bool(data.get("publish_now", False)),
                force_publish=bool(data.get("force_publish", False)),
                artist=data.get("artist"),
                title=data.get("title"),
                expected_revision=data.get("expected_revision"),
            )
        if msg_type == "force_export":
            return ForceExportCommand(request_id=data["request_id"], song_id=data["song_id"])
        if msg_type == "check_models":
            return CheckModelsCommand(request_id=data["request_id"])
        if msg_type == "download_model":
            return DownloadModelCommand(
                request_id=data["request_id"],
                model_id=data["model_id"],
                source=data.get("source", "auto"),
                local_path=data.get("local_path"),
                proxy_url=data.get("proxy_url"),
            )
        if msg_type == "update_settings":
            return UpdateSettingsCommand(
                request_id=data["request_id"],
                settings=_parse_settings(data["settings"]),
            )
        if msg_type == "export_diagnostics":
            return ExportDiagnosticsCommand(request_id=data["request_id"])
        if msg_type == "shutdown":
            return ShutdownCommand(request_id=data["request_id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ProtocolError(f"命令字段无效 ({msg_type}): {exc}") from exc

    raise ProtocolError(f"未知命令类型: {msg_type!r}")


def deserialize_event(line: str) -> WorkerEvent:
    data = _parse_envelope(line)
    msg_type = data["type"]
    try:
        if msg_type == "snapshot":
            raw_settings = data.get("settings")
            return SnapshotEvent(
                songs=tuple(_parse_song_summary(item) for item in data.get("songs", ())),
                batches=tuple(_parse_batch_summary(item) for item in data.get("batches", ())),
                active_task_id=data.get("active_task_id"),
                overall_progress_pct=int(data.get("overall_progress_pct", 0)),
                models=tuple(_parse_model_item(item) for item in data.get("models", ())),
                settings=_parse_settings(raw_settings) if isinstance(raw_settings, dict) else None,
                gpus=tuple(GpuOption(**item) for item in data.get("gpus", ())),
                batch_warnings=tuple(data.get("batch_warnings", ())),
            )
        if msg_type == "model_progress":
            return ModelProgressEvent(
                data["request_id"], data["model_id"], int(data["progress_pct"]), data["message_zh"]
            )
        if msg_type == "review_saved":
            return ReviewSavedEvent(data["request_id"], data["song_id"])
        if msg_type == "audition_ready":
            return AuditionReadyEvent(data["request_id"], data["track"], data["pcm_path"])
        if msg_type == "task_progress":
            return TaskProgressEvent(
                task_id=data["task_id"],
                song_id=data["song_id"],
                stage=data["stage"],
                progress_pct=int(data["progress_pct"]),
                message_zh=data["message_zh"],
            )
        if msg_type == "song_updated":
            return SongUpdatedEvent(song=_parse_song_summary(data["song"]))
        if msg_type == "review_detail":
            return ReviewDetailEvent(
                request_id=data["request_id"],
                song_id=data["song_id"],
                artist=data["artist"],
                title=data["title"],
                lyrics_text=str(data.get("lyrics_text", "")),
                pitch_summary_zh=str(data.get("pitch_summary_zh", "")),
                vocals_path=data.get("vocals_path"),
                original_path=data.get("original_path"),
                review_dir=data.get("review_dir"),
                accompaniment_path=data.get("accompaniment_path"),
                revision=data.get("revision"),
            )
        if msg_type == "batch_updated":
            return BatchUpdatedEvent(
                batches=tuple(_parse_batch_summary(item) for item in data.get("batches", ()))
            )
        if msg_type == "model_status":
            return ModelStatusEvent(
                models=tuple(_parse_model_item(item) for item in data.get("models", ()))
            )
        if msg_type == "log":
            return LogEvent(
                level=data["level"],
                message_zh=data["message_zh"],
                song_id=data.get("song_id"),
            )
        if msg_type == "diagnostics_exported":
            return DiagnosticsExportedEvent(
                request_id=data["request_id"],
                file_path=data["file_path"],
                message_zh=data["message_zh"],
            )
        if msg_type == "error":
            return ErrorEvent(
                code=data["code"],
                message_zh=data["message_zh"],
                recoverable=bool(data.get("recoverable", True)),
                action_hint_zh=str(data.get("action_hint_zh", "")),
                request_id=data.get("request_id"),
                saved_revision=data.get("saved_revision"),
            )
    except (KeyError, TypeError, ValueError) as exc:
        raise ProtocolError(f"事件字段无效 ({msg_type}): {exc}") from exc

    raise ProtocolError(f"未知事件类型: {msg_type!r}")
