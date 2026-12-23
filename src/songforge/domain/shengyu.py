"""Shengyu 0.6.1 compatibility rules, naming sanitization, and suite validation.

All limits and regexes in this module are verified against the locally installed
Shengyu 0.6.1 ``app.asar`` (``Kp``, ``n0``, ``Zp``, ``hu``, ``qm``, ``ou``, ``Wr``).
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass

from songforge.domain.models import (
    AudioProbeInfo,
    PitchNote,
    ReviewFlag,
    SuiteFilenames,
    ValidationIssue,
    ValidationReport,
    ValidationSeverity,
)

# Verified hard limits from Shengyu 0.6.1 app.asar
SHENGYU_MAX_TRACK_BYTES = 83_886_080  # 80 MiB
SHENGYU_MAX_DURATION_SEC = 900.0  # 15 minutes
SHENGYU_MAX_DURATION_DIFF_SEC = 0.25
SHENGYU_MAX_LYRICS_BYTES = 2_097_152  # 2 MiB
SHENGYU_MAX_REFERENCE_BYTES = 2_097_152  # 2 MiB
SHENGYU_MAX_NOTES = 20_000
SHENGYU_NOTE_OVERLAP_TOLERANCE = 1e-8
SHENGYU_LRC_DURATION_SLACK_SEC = 0.5
SHENGYU_REF_DURATION_SLACK_SEC = 0.05
SHENGYU_MAX_BATCH_SONGS = 100
SHENGYU_MAX_BATCH_BYTES = 1_073_741_824  # 1 GiB


@dataclass(frozen=True, slots=True)
class TrackFormatRule:
    """Allowed ffprobe container tokens and audio codecs for a Shengyu-supported extension."""

    containers: frozenset[str]
    codecs: frozenset[str]


SHENGYU_TRACK_FORMAT_RULES: dict[str, TrackFormatRule] = {
    "mp3": TrackFormatRule(
        containers=frozenset({"mp3"}),
        codecs=frozenset({"mp3"}),
    ),
    "wav": TrackFormatRule(
        containers=frozenset({"wav"}),
        codecs=frozenset({"pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_f32le", "pcm_u8"}),
    ),
    "m4a": TrackFormatRule(
        containers=frozenset({"m4a", "mp4", "mov"}),
        codecs=frozenset({"aac"}),
    ),
    "ogg": TrackFormatRule(
        containers=frozenset({"ogg"}),
        codecs=frozenset({"vorbis", "opus"}),
    ),
    "flac": TrackFormatRule(
        containers=frozenset({"flac"}),
        codecs=frozenset({"flac"}),
    ),
    "aac": TrackFormatRule(
        containers=frozenset({"aac", "adts"}),
        codecs=frozenset({"aac"}),
    ),
    "opus": TrackFormatRule(
        containers=frozenset({"ogg", "opus"}),
        codecs=frozenset({"opus"}),
    ),
    "webm": TrackFormatRule(
        containers=frozenset({"webm"}),
        codecs=frozenset({"opus", "vorbis"}),
    ),
}

SHENGYU_SUPPORTED_EXTENSIONS = frozenset(SHENGYU_TRACK_FORMAT_RULES)
SHENGYU_SUPPORTED_CODECS = frozenset(
    codec for rule in SHENGYU_TRACK_FORMAT_RULES.values() for codec in rule.codecs
)

# Role suffixes recognized or stripped by Shengyu Kp / JSON matcher
_SHENGYU_ROLE_SUFFIX_RE = re.compile(
    r"[._ -]+(?:instrumental|伴奏|original|原唱|reference)$",
    re.IGNORECASE,
)
_WINDOWS_ILLEGAL_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_WINDOWS_RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_LRC_OFFSET_RE = re.compile(r"\[offset\s*:\s*([+-]?\d+)\s*\]", re.IGNORECASE)
_LRC_TIMESTAMP_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")

_SAFE_GUARD_SUFFIX = "（原曲）"
_MAX_STEM_CHARS = 120


def _check_track_format(probe: AudioProbeInfo) -> tuple[str, str] | None:
    """Validate extension/container/codec tuple shared by direct-copy and publish gates."""
    ext = probe.extension.lower().lstrip(".")
    codec = probe.codec.lower().strip()
    containers = {token.strip().lower() for token in probe.container.split(",") if token.strip()}

    rule = SHENGYU_TRACK_FORMAT_RULES.get(ext)
    if rule is None:
        return "UNSUPPORTED_EXTENSION", f"扩展名 .{ext} 不在兼容音频格式内"
    if not containers or not (containers & rule.containers):
        actual = probe.container.strip() or "未知容器"
        return "UNSUPPORTED_CONTAINER", f"容器 {actual} 与扩展名 .{ext} 不匹配或不受支持"
    if codec == "alac":
        return "UNSUPPORTED_CODEC", "M4A/ALAC 编码兼容性不足"
    if codec not in rule.codecs:
        actual_codec = codec or "未知"
        return "UNSUPPORTED_CODEC", f"音频编码 {actual_codec} 与 .{ext} 组合不受支持"
    return None


def is_original_direct_copy_eligible(probe: AudioProbeInfo) -> tuple[bool, str]:
    """Return whether an input track can be copied byte-for-byte as Canonical Original."""
    fmt_issue = _check_track_format(probe)
    if fmt_issue is not None:
        _, reason = fmt_issue
        return False, f"{reason}，需转码为 320k MP3"
    if probe.size_bytes <= 0:
        return False, "原唱文件大小为 0 字节"
    if probe.size_bytes > SHENGYU_MAX_TRACK_BYTES:
        return False, "原唱体积超过 80 MiB 单轨上限，需转码为 320k MP3"
    if not math.isfinite(probe.duration_sec) or probe.duration_sec <= 0:
        return False, "原唱时长无效"
    if probe.duration_sec > SHENGYU_MAX_DURATION_SEC:
        return False, "原唱时长超过 15 分钟（900 秒）上限"
    return True, "原唱格式、容器、编码与大小均符合要求，可直接复制原文件"


def parse_artist_title_from_filename(filename: str) -> tuple[str, str]:
    """Split ``filename`` using Shengyu's exact first ``' - '`` delimiter rule."""
    # Strip directory prefix and last extension
    base = filename.replace("\\", "/").rsplit("/", 1)[-1]
    stem = base.rsplit(".", 1)[0] if "." in base else base
    stem = stem.strip()
    if " - " in stem:
        artist, title = stem.split(" - ", 1)
        artist = artist.strip() or "未知歌手"
        title = title.strip() or stem
        return artist, title
    return "未知歌手", stem or "未命名歌曲"


def _sanitize_component(text: str) -> str:
    cleaned = _WINDOWS_ILLEGAL_CHARS_RE.sub("_", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned


def _neutralize_windows_reserved(stem: str) -> str:
    # Check base before first dot as Windows does
    head = stem.split(".", 1)[0].upper()
    if head in _WINDOWS_RESERVED_NAMES:
        return f"{stem}_track"
    return stem


def build_safe_stem(
    artist: str,
    title: str,
    *,
    existing_stems: set[str] | None = None,
    version_suffix: str | None = None,
) -> str:
    """Build a Windows-safe and Shengyu-Kp-safe base stem with collision handling."""
    clean_artist = _sanitize_component(artist)
    clean_title = _sanitize_component(title)

    if clean_artist and clean_artist != "未知歌手" and clean_title:
        stem = f"{clean_artist} - {clean_title}"
    elif clean_title:
        stem = clean_title
    elif clean_artist:
        stem = clean_artist
    else:
        stem = "未命名歌曲"

    stem = stem[:_MAX_STEM_CHARS].rstrip(" .")
    stem = _neutralize_windows_reserved(stem)

    # Guard against titles whose own suffix collides with Shengyu Kp role regexes
    if _SHENGYU_ROLE_SUFFIX_RE.search(stem):
        stem = f"{stem}{_SAFE_GUARD_SUFFIX}"

    if version_suffix:
        candidate = f"{stem} ({_sanitize_component(version_suffix)})"
    else:
        candidate = stem

    if existing_stems is None:
        return candidate

    lowered = {s.lower() for s in existing_stems}
    if candidate.lower() not in lowered:
        return candidate

    version = 2
    while True:
        numbered = f"{stem} (v{version})"
        if numbered.lower() not in lowered:
            return numbered
        version += 1


def derive_suite_filenames(
    safe_stem: str,
    original_ext: str,
    accomp_ext: str,
    *,
    include_lyrics: bool = True,
    include_reference: bool = True,
) -> SuiteFilenames:
    """Derive exact Shengyu-paired filenames from a safe stem."""
    orig_ext = original_ext.lower().lstrip(".")
    acc_ext = accomp_ext.lower().lstrip(".")
    return SuiteFilenames(
        safe_stem=safe_stem,
        original=f"{safe_stem}.{orig_ext}",
        accompaniment=f"{safe_stem}_伴奏.{acc_ext}",
        lyrics=f"{safe_stem}.lrc" if include_lyrics else None,
        reference=f"{safe_stem}.reference.json" if include_reference else None,
    )


def validate_lrc_content(text: str, original_duration_sec: float) -> list[ValidationIssue]:
    """Validate LRC content against Shengyu 0.6.1 ``hu`` / ``ou`` / ``Zp`` rules."""
    issues: list[ValidationIssue] = []
    raw = text.encode("utf-8")
    if len(raw) == 0:
        issues.append(
            ValidationIssue(
                code="LRC_EMPTY",
                severity=ValidationSeverity.HARD,
                message_zh="LRC 歌词内容为空",
            )
        )
        return issues

    if len(raw) > SHENGYU_MAX_LYRICS_BYTES:
        issues.append(
            ValidationIssue(
                code="LRC_TOO_LARGE",
                severity=ValidationSeverity.HARD,
                message_zh="LRC 歌词体积超过 2 MiB 上限",
                detail=f"{len(raw)} bytes > {SHENGYU_MAX_LYRICS_BYTES}",
            )
        )

    # Shengyu hu subtracts the LAST [offset:ms] tag and clamps timestamps to >= 0
    offsets = _LRC_OFFSET_RE.findall(text)
    offset_ms = int(offsets[-1]) if offsets else 0

    timestamps_sec: list[float] = []
    for match in _LRC_TIMESTAMP_RE.finditer(text):
        minutes = int(match.group(1))
        seconds = int(match.group(2))
        frac = match.group(3) or ""
        if len(frac) == 1:
            frac_ms = int(frac) * 100
        elif len(frac) == 2:
            frac_ms = int(frac) * 10
        elif len(frac) == 3:
            frac_ms = int(frac)
        else:
            frac_ms = 0
        raw_ms = (minutes * 60 + seconds) * 1000 + frac_ms
        adjusted_ms = max(0, raw_ms - offset_ms)
        timestamps_sec.append(adjusted_ms / 1000.0)

    if not timestamps_sec:
        issues.append(
            ValidationIssue(
                code="LRC_NO_TIMESTAMPS",
                severity=ValidationSeverity.HARD,
                message_zh="LRC 缺少有效时间轴标记（至少需要一条 [mm:ss.xx]）",
            )
        )
        return issues

    max_allowed = original_duration_sec + SHENGYU_LRC_DURATION_SLACK_SEC
    max_ts = max(timestamps_sec)
    if max_ts > max_allowed + 1e-9:
        issues.append(
            ValidationIssue(
                code="LRC_TIMESTAMP_OUT_OF_RANGE",
                severity=ValidationSeverity.HARD,
                message_zh="LRC 歌词最大时间戳超出歌曲时长允许范围（曲长 + 0.5 秒）",
                detail=f"max_ts={max_ts:.3f}s > {max_allowed:.3f}s",
            )
        )

    return issues


def serialize_compact_reference(notes: Sequence[PitchNote]) -> bytes:
    """Serialize notes to compact UTF-8 JSON (no BOM, only start/end/midi)."""
    ordered = sorted(notes, key=lambda n: (n.start, n.end))
    payload = [
        {"start": note.start, "end": note.end, "midi": note.midi}
        for note in ordered
    ]
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def validate_reference_notes(
    notes: Sequence[PitchNote],
    original_duration_sec: float,
) -> tuple[list[ValidationIssue], bytes | None]:
    """Validate pitch reference notes against Shengyu ``qm`` / ``ou`` / ``Wr`` rules."""
    issues: list[ValidationIssue] = []

    if len(notes) == 0:
        issues.append(
            ValidationIssue(
                code="REF_EMPTY",
                severity=ValidationSeverity.HARD,
                message_zh="旋律参考不包含任何音符",
            )
        )
        return issues, None

    if len(notes) > SHENGYU_MAX_NOTES:
        issues.append(
            ValidationIssue(
                code="REF_TOO_MANY_NOTES",
                severity=ValidationSeverity.HARD,
                message_zh=f"旋律参考音符数超过上限（{SHENGYU_MAX_NOTES} 个）",
                detail=f"{len(notes)} > {SHENGYU_MAX_NOTES}",
            )
        )
        return issues, None

    max_end = min(
        SHENGYU_MAX_DURATION_SEC + SHENGYU_REF_DURATION_SLACK_SEC,
        original_duration_sec + SHENGYU_REF_DURATION_SLACK_SEC,
    )

    finite_notes: list[PitchNote] = []
    for idx, note in enumerate(notes):
        if not (
            math.isfinite(note.start)
            and math.isfinite(note.end)
            and math.isfinite(note.midi)
        ):
            issues.append(
                ValidationIssue(
                    code="REF_NON_FINITE_VALUE",
                    severity=ValidationSeverity.HARD,
                    message_zh="旋律参考包含无效数值（NaN 或无穷大）",
                    detail=f"note[{idx}]={note}",
                )
            )
            continue

        if not (0.0 <= note.midi <= 127.0):
            issues.append(
                ValidationIssue(
                    code="REF_MIDI_OUT_OF_RANGE",
                    severity=ValidationSeverity.HARD,
                    message_zh="旋律参考包含越界 MIDI 音高（必须在 0–127 之间）",
                    detail=f"note[{idx}].midi={note.midi}",
                )
            )

        if note.start < 0.0 or note.end <= note.start or note.end > max_end + 1e-9:
            issues.append(
                ValidationIssue(
                    code="REF_TIME_OUT_OF_RANGE",
                    severity=ValidationSeverity.HARD,
                    message_zh="旋律参考音符时间越界或起止倒挂",
                    detail=f"note[{idx}]=({note.start}, {note.end}), max_end={max_end:.3f}",
                )
            )

        finite_notes.append(note)

    if issues:
        return issues, None

    ordered = sorted(finite_notes, key=lambda n: (n.start, n.end))
    for i in range(1, len(ordered)):
        prev = ordered[i - 1]
        curr = ordered[i]
        if curr.start < prev.end - SHENGYU_NOTE_OVERLAP_TOLERANCE:
            issues.append(
                ValidationIssue(
                    code="REF_NOTES_OVERLAP",
                    severity=ValidationSeverity.HARD,
                    message_zh="旋律参考存在重叠音符区间",
                    detail=f"prev.end={prev.end} > curr.start={curr.start}",
                )
            )
            return issues, None

    raw = serialize_compact_reference(ordered)
    if len(raw) > SHENGYU_MAX_REFERENCE_BYTES:
        issues.append(
            ValidationIssue(
                code="REF_TOO_LARGE",
                severity=ValidationSeverity.HARD,
                message_zh="reference.json 体积超过 2 MiB 上限",
                detail=f"{len(raw)} bytes > {SHENGYU_MAX_REFERENCE_BYTES}",
            )
        )
        return issues, None

    return [], raw


def _validate_track_probe(
    probe: AudioProbeInfo,
    *,
    role_prefix: str,
    role_label: str,
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    fmt_issue = _check_track_format(probe)
    if fmt_issue is not None:
        code_suffix, reason = fmt_issue
        issues.append(
            ValidationIssue(
                code=f"{role_prefix}_{code_suffix}",
                severity=ValidationSeverity.HARD,
                message_zh=f"{role_label}{reason}",
            )
        )
    if probe.size_bytes <= 0 or probe.size_bytes > SHENGYU_MAX_TRACK_BYTES:
        issues.append(
            ValidationIssue(
                code=f"{role_prefix}_SIZE_OUT_OF_RANGE",
                severity=ValidationSeverity.HARD,
                message_zh=f"{role_label}体积无效或超过 80 MiB 上限",
                detail=f"{probe.size_bytes} bytes",
            )
        )
    if not math.isfinite(probe.duration_sec) or probe.duration_sec <= 0:
        issues.append(
            ValidationIssue(
                code=f"{role_prefix}_DURATION_INVALID",
                severity=ValidationSeverity.HARD,
                message_zh=f"{role_label}解码时长无效",
            )
        )
    elif probe.duration_sec > SHENGYU_MAX_DURATION_SEC:
        issues.append(
            ValidationIssue(
                code=f"{role_prefix}_DURATION_TOO_LONG",
                severity=ValidationSeverity.HARD,
                message_zh=(
                    f"{role_label}超过 15 分钟（900 秒）上限，"
                    "为保护歌曲完整性已停止发布"
                ),
                detail=f"{probe.duration_sec:.3f}s > {SHENGYU_MAX_DURATION_SEC}s",
            )
        )
    return issues


def validate_song_suite(
    *,
    original: AudioProbeInfo,
    accompaniment: AudioProbeInfo,
    lrc_text: str | None = None,
    reference_notes: Sequence[PitchNote] | None = None,
    review_flags: Sequence[ReviewFlag] = (),
) -> ValidationReport:
    """Validate an entire song suite before publishing into ``Output/Bxxxx/``."""
    hard_errors: list[ValidationIssue] = []

    hard_errors.extend(
        _validate_track_probe(original, role_prefix="ORIGINAL", role_label="原唱")
    )
    hard_errors.extend(
        _validate_track_probe(accompaniment, role_prefix="ACCOMPANIMENT", role_label="伴奏")
    )

    if (
        math.isfinite(original.duration_sec)
        and math.isfinite(accompaniment.duration_sec)
        and original.duration_sec > 0
        and accompaniment.duration_sec > 0
    ):
        diff = abs(original.duration_sec - accompaniment.duration_sec)
        if diff > SHENGYU_MAX_DURATION_DIFF_SEC + 1e-9:
            hard_errors.append(
                ValidationIssue(
                    code="DURATION_MISMATCH",
                    severity=ValidationSeverity.HARD,
                    message_zh="原唱与伴奏解码时长差超过 0.25 秒上限",
                    detail=(
                        f"|{original.duration_sec:.3f} - {accompaniment.duration_sec:.3f}| "
                        f"= {diff:.3f}s > {SHENGYU_MAX_DURATION_DIFF_SEC}s"
                    ),
                )
            )

    if lrc_text is not None:
        hard_errors.extend(validate_lrc_content(lrc_text, original.duration_sec))

    if reference_notes is not None:
        ref_issues, _ = validate_reference_notes(reference_notes, original.duration_sec)
        hard_errors.extend(ref_issues)

    return ValidationReport(
        hard_errors=tuple(hard_errors),
        review_flags=tuple(dict.fromkeys(review_flags)),
    )
