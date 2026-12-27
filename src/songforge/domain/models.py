"""Core domain models, enums, and value objects for SongForge."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal


class TaskStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class SongDraftStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    REVIEW = "review"
    READY = "ready"
    PUBLISHING = "publishing"
    PUBLISHED = "published"
    FAILED = "failed"


class ArtifactRole(StrEnum):
    SOURCE = "source"
    ORIGINAL = "original"
    ACCOMPANIMENT = "accompaniment"
    VOCALS = "vocals"
    LYRICS = "lyrics"
    PITCH_REFERENCE = "pitch_reference"


class LyricsSource(StrEnum):
    LOCAL_LRC = "local_lrc"
    LRCLIB = "lrclib"
    LOCAL_ASR = "local_asr"
    MANUAL = "manual"
    NONE = "none"


class PitchSource(StrEnum):
    AUTO_F0 = "auto_f0"
    MANUAL = "manual"
    OMITTED_BY_USER = "omitted_by_user"
    NONE = "none"


class ReviewFlag(StrEnum):
    ASR_LYRICS_UNVERIFIED = "asr_lyrics_unverified"
    LRCLIB_LOW_CONFIDENCE = "lrclib_low_confidence"
    LYRICS_MISSING = "lyrics_missing"
    PITCH_LOW_CONFIDENCE = "pitch_low_confidence"
    PITCH_LOW_COVERAGE = "pitch_low_coverage"
    PITCH_UNSTABLE = "pitch_unstable"
    PITCH_EXTRACTION_FAILED = "pitch_extraction_failed"
    METADATA_AMBIGUOUS = "metadata_ambiguous"
    MANUAL_DRAFT = "manual_draft"


class ReleasePolicy(StrEnum):
    STAGING_DEFAULT = "staging_default"
    DIRECT_ALL = "direct_all"


class SeparationProfile(StrEnum):
    ROCK_QUALITY = "rock_quality"
    FAST_GPU = "fast_gpu"

    @property
    def model_id(self) -> ModelId:
        return ModelId.MDX if self == SeparationProfile.FAST_GPU else ModelId.MEL


class ModelId(StrEnum):
    MEL = "mel-kim-fp16"
    MDX = "uvr-voc-ft"
    SWIFT = "swift-f0-0.3.0"
    WHISPER = "small-en-q5_1"
    WHISPER_RUNTIME = "whisper-vulkan"


class AccompanimentFormat(StrEnum):
    MP3_320 = "mp3_320"
    FLAC = "flac"


class ValidationSeverity(StrEnum):
    HARD = "hard"
    SOFT = "soft"


@dataclass(frozen=True, slots=True)
class PitchNote:
    """Single monophonic note in Shengyu reference.json format."""

    start: float
    end: float
    midi: float


@dataclass(frozen=True, slots=True)
class PitchMetrics:
    """Diagnostic quality metrics kept in SQLite (never emitted into reference.json)."""

    voiced_seconds: float
    total_coverage: float
    active_coverage: float
    stability_ratio: float
    mean_confidence: float
    note_count: int
    model_id: str = ""
    is_reliable: bool = False


@dataclass(frozen=True, slots=True)
class AudioProbeInfo:
    """Decoded media properties returned by ffprobe/FFmpeg adapter."""

    path: str
    extension: str
    container: str
    codec: str
    sample_rate: int
    channels: int
    duration_sec: float
    size_bytes: int


@dataclass(frozen=True, slots=True)
class SongMetadata:
    """Track metadata used for naming and privacy-safe LRCLIB lookup."""

    artist: str
    title: str
    album: str = ""
    duration_sec: float = 0.0
    source_filename: str = ""


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    code: str
    severity: ValidationSeverity
    message_zh: str
    detail: str = ""


@dataclass(frozen=True, slots=True)
class ValidationReport:
    hard_errors: tuple[ValidationIssue, ...] = ()
    soft_issues: tuple[ValidationIssue, ...] = ()
    review_flags: tuple[ReviewFlag, ...] = ()

    @property
    def has_hard_errors(self) -> bool:
        return len(self.hard_errors) > 0

    @property
    def needs_review(self) -> bool:
        return len(self.review_flags) > 0 or len(self.soft_issues) > 0

    def can_publish(self, *, release_policy: ReleasePolicy, force: bool = False) -> bool:
        """Hard errors can never be bypassed by direct_all or force publish."""
        if self.has_hard_errors:
            return False
        if not self.needs_review:
            return True
        return force or release_policy == ReleasePolicy.DIRECT_ALL


@dataclass(frozen=True, slots=True)
class SuiteFilenames:
    """Aligned filenames for a single Shengyu-importable song folder."""

    safe_stem: str
    original: str
    accompaniment: str
    lyrics: str | None = None
    reference: str | None = None


@dataclass(frozen=True, slots=True)
class ArtifactRecord:
    song_id: str
    revision: int
    role: ArtifactRole
    path: str
    size_bytes: int
    sha256: str
    duration_sec: float | None = None
    source: str = ""
    parent_fingerprints: dict[str, str] = field(default_factory=dict)
    model_hash: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    manual_locked: bool = False


@dataclass(frozen=True, slots=True)
class SongSummary:
    """Read-only projection sent over JSONL to the UI."""

    song_id: str
    display_name: str
    artist: str
    title: str
    source_path: str
    input_sha256: str
    draft_status: SongDraftStatus
    published_revision: int | None = None
    published_batch_id: str | None = None
    published_original_sha256: str | None = None
    separation_state: Literal["pending", "running", "done", "failed"] = "pending"
    lyrics_state: Literal["pending", "running", "done", "review", "failed"] = "pending"
    lyrics_source: LyricsSource = LyricsSource.NONE
    pitch_state: Literal["pending", "running", "done", "review", "omitted", "failed"] = "pending"
    pitch_source: PitchSource = PitchSource.NONE
    review_flags: tuple[ReviewFlag, ...] = ()
    hard_errors: tuple[str, ...] = ()
    manual_lyrics_locked: bool = False
    manual_pitch_locked: bool = False
    forced_publish: bool = False
    progress_pct: int = 0
    status_message_zh: str = ""
    manual_draft: bool = False
    draft_pitch_action: Literal["keep", "omit", "unchanged"] = "unchanged"

    @property
    def can_delete_failed_record(self) -> bool:
        """Only an unpublished failure without a saved edit can be discarded."""
        return (
            self.draft_status == SongDraftStatus.FAILED
            and self.published_revision is None
            and not self.published_batch_id
            and not self.manual_draft
            and not self.manual_lyrics_locked
            and not self.manual_pitch_locked
        )


@dataclass(frozen=True, slots=True)
class BatchSummary:
    batch_id: str
    folder_path: str
    song_count: int
    total_bytes: int
    song_ids: tuple[str, ...] = ()
