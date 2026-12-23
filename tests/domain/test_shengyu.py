"""Tests for Shengyu 0.6.1 compatibility rules, naming sanitization, LRC, and reference.json."""

from __future__ import annotations

import json
import math

import pytest

from songforge.domain.models import (
    AudioProbeInfo,
    PitchNote,
    ReleasePolicy,
    ReviewFlag,
)
from songforge.domain.shengyu import (
    SHENGYU_MAX_DURATION_SEC,
    SHENGYU_MAX_LYRICS_BYTES,
    SHENGYU_MAX_NOTES,
    SHENGYU_MAX_REFERENCE_BYTES,
    SHENGYU_MAX_TRACK_BYTES,
    build_safe_stem,
    derive_suite_filenames,
    is_original_direct_copy_eligible,
    parse_artist_title_from_filename,
    serialize_compact_reference,
    validate_lrc_content,
    validate_reference_notes,
    validate_song_suite,
)


def _probe(
    *,
    path: str = "E:/songs/Bon Jovi - It's My Life.mp3",
    extension: str = "mp3",
    container: str = "mp3",
    codec: str = "mp3",
    sample_rate: int = 44100,
    channels: int = 2,
    duration_sec: float = 224.65,
    size_bytes: int = 9_649_307,
) -> AudioProbeInfo:
    return AudioProbeInfo(
        path=path,
        extension=extension,
        container=container,
        codec=codec,
        sample_rate=sample_rate,
        channels=channels,
        duration_sec=duration_sec,
        size_bytes=size_bytes,
    )


class TestOriginalEligibility:
    @pytest.mark.parametrize(
        ("extension", "container", "codec"),
        [
            ("mp3", "mp3", "mp3"),
            ("wav", "wav", "pcm_s16le"),
            ("wav", "wav", "pcm_s24le"),
            ("flac", "flac", "flac"),
            ("m4a", "mov,mp4,m4a,3gp,3g2,mj2", "aac"),
            ("ogg", "ogg", "vorbis"),
            ("ogg", "ogg", "opus"),
            ("aac", "aac", "aac"),
            ("opus", "ogg", "opus"),
            ("webm", "matroska,webm", "opus"),
            ("webm", "matroska,webm", "vorbis"),
        ],
    )
    def test_compatible_format_combinations_pass_both_direct_copy_and_suite_validation(
        self, extension: str, container: str, codec: str
    ) -> None:
        track = _probe(
            path=f"E:/songs/Track.{extension}",
            extension=extension,
            container=container,
            codec=codec,
        )
        assert is_original_direct_copy_eligible(track)[0] is True
        report = validate_song_suite(original=track, accompaniment=_probe())
        assert report.has_hard_errors is False

    def test_m4a_alac_is_rejected_for_direct_copy_and_publish(self) -> None:
        alac = _probe(
            path="E:/songs/Track.m4a",
            extension="m4a",
            container="mov,mp4,m4a,3gp,3g2,mj2",
            codec="alac",
        )
        ok, reason = is_original_direct_copy_eligible(alac)
        assert ok is False
        assert "ALAC" in reason
        report = validate_song_suite(original=alac, accompaniment=_probe())
        assert report.has_hard_errors is True
        assert any(i.code == "ORIGINAL_UNSUPPORTED_CODEC" for i in report.hard_errors)

    @pytest.mark.parametrize(
        ("extension", "container", "codec", "expected_code"),
        [
            ("m4a", "mov,mp4,m4a,3gp,3g2,mj2", "mp3", "ORIGINAL_UNSUPPORTED_CODEC"),
            ("m4a", "mov,mp4,m4a,3gp,3g2,mj2", "flac", "ORIGINAL_UNSUPPORTED_CODEC"),
            ("m4a", "mov,mp4,m4a,3gp,3g2,mj2", "ac3", "ORIGINAL_UNSUPPORTED_CODEC"),
            ("m4a", "mov,mp4,m4a,3gp,3g2,mj2", "", "ORIGINAL_UNSUPPORTED_CODEC"),
            ("wav", "wav", "adpcm_ms", "ORIGINAL_UNSUPPORTED_CODEC"),
            ("wav", "wav", "unknown", "ORIGINAL_UNSUPPORTED_CODEC"),
            ("mp3", "mp3", "", "ORIGINAL_UNSUPPORTED_CODEC"),
            ("webm", "matroska,webm", "aac", "ORIGINAL_UNSUPPORTED_CODEC"),
            ("mp3", "flac", "mp3", "ORIGINAL_UNSUPPORTED_CONTAINER"),
            ("m4a", "mp3", "aac", "ORIGINAL_UNSUPPORTED_CONTAINER"),
            ("wav", "", "pcm_s16le", "ORIGINAL_UNSUPPORTED_CONTAINER"),
            ("wma", "asf", "wmav2", "ORIGINAL_UNSUPPORTED_EXTENSION"),
        ],
    )
    def test_incompatible_or_unknown_format_combinations_blocked_in_both_stages(
        self, extension: str, container: str, codec: str, expected_code: str
    ) -> None:
        bad = _probe(
            path=f"E:/songs/Bad.{extension}",
            extension=extension,
            container=container,
            codec=codec,
        )
        assert is_original_direct_copy_eligible(bad)[0] is False
        report = validate_song_suite(original=bad, accompaniment=_probe())
        assert report.has_hard_errors is True
        assert any(i.code == expected_code for i in report.hard_errors)

        accomp_report = validate_song_suite(original=_probe(), accompaniment=bad)
        assert accomp_report.has_hard_errors is True
        assert any(
            i.code == expected_code.replace("ORIGINAL_", "ACCOMPANIMENT_")
            for i in accomp_report.hard_errors
        )

    def test_unsupported_extension_or_oversized_track_requires_transcode(self) -> None:
        assert is_original_direct_copy_eligible(_probe(extension="wma", codec="wmav2"))[0] is False
        assert (
            is_original_direct_copy_eligible(_probe(size_bytes=SHENGYU_MAX_TRACK_BYTES + 1))[0]
            is False
        )
        assert (
            is_original_direct_copy_eligible(_probe(size_bytes=SHENGYU_MAX_TRACK_BYTES))[0]
            is True
        )


class TestNamingAndSanitization:
    def test_parse_artist_title_matches_shengyu_first_delimiter_rule(self) -> None:
        assert parse_artist_title_from_filename("Bon Jovi - It's My Life.mp3") == (
            "Bon Jovi",
            "It's My Life",
        )
        assert parse_artist_title_from_filename("AC-DC - Back in Black - Live.flac") == (
            "AC-DC",
            "Back in Black - Live",
        )
        assert parse_artist_title_from_filename("Untitled Song.mp3") == (
            "未知歌手",
            "Untitled Song",
        )

    @pytest.mark.parametrize(
        "title",
        [
            "My Song_伴奏",
            "My Song.instrumental",
            "My Song - 伴奏",
            "My Song_原唱",
            "My Song.Original",
            "My Song.reference",
        ],
    )
    def test_suffix_colliding_with_shengyu_role_regex_gets_safe_guard_suffix(
        self, title: str
    ) -> None:
        stem = build_safe_stem("Artist", title)
        assert stem.endswith("（原曲）")
        suite = derive_suite_filenames(stem, "mp3", "mp3")
        assert suite.original == f"{stem}.mp3"
        assert suite.accompaniment == f"{stem}_伴奏.mp3"
        assert suite.lyrics == f"{stem}.lrc"
        assert suite.reference == f"{stem}.reference.json"

    def test_sanitizes_windows_illegal_chars_and_reserved_names_and_disambiguates_versions(
        self,
    ) -> None:
        assert build_safe_stem("AC/DC", 'Who:Made*Who?"<>|') == "AC_DC - Who_Made_Who_"
        reserved = build_safe_stem("", "CON")
        assert reserved.upper() != "CON"
        stem_v2 = build_safe_stem(
            "Linkin Park", "In the End", existing_stems={"linkin park - in the end"}
        )
        assert stem_v2 == "Linkin Park - In the End (v2)"
        assert (
            build_safe_stem(
                "Linkin Park",
                "In the End",
                existing_stems={
                    "linkin park - in the end",
                    "linkin park - in the end (v2)",
                },
            )
            == "Linkin Park - In the End (v3)"
        )

    def test_preserves_apostrophe_in_bon_jovi_title(self) -> None:
        assert build_safe_stem("Bon Jovi", "It's My Life") == "Bon Jovi - It's My Life"


class TestLrcValidation:
    def test_valid_lrc_with_multi_timestamps_and_offset_passes_boundary(self) -> None:
        lrc = "[offset:100]\n[offset:200]\n[00:00.10][00:30.70]Chorus line\n"
        # Subtracting last offset (200ms): 0.10->0.00, 30.70->30.50 (exact 30.0 + 0.5 boundary)
        assert validate_lrc_content(lrc, original_duration_sec=30.0) == []

    def test_lrc_timestamp_exceeding_duration_plus_half_second_fails(self) -> None:
        lrc = "[00:30.501]Too late\n"
        issues = validate_lrc_content(lrc, original_duration_sec=30.0)
        assert any(i.code == "LRC_TIMESTAMP_OUT_OF_RANGE" for i in issues)

    def test_lrc_without_timestamps_or_exceeding_2mib_fails(self) -> None:
        assert any(
            i.code == "LRC_NO_TIMESTAMPS"
            for i in validate_lrc_content("Just plain text", original_duration_sec=60.0)
        )
        huge = "[00:01.00]" + ("a" * (SHENGYU_MAX_LYRICS_BYTES + 10))
        assert any(
            i.code == "LRC_TOO_LARGE"
            for i in validate_lrc_content(huge, original_duration_sec=60.0)
        )


class TestReferenceValidation:
    def test_compact_serialization_for_20000_notes_stays_under_2mib_without_bom(self) -> None:
        notes = [
            PitchNote(start=round(i * 0.04, 3), end=round(i * 0.04 + 0.035, 3), midi=60.25)
            for i in range(SHENGYU_MAX_NOTES)
        ]
        issues, payload = validate_reference_notes(notes, original_duration_sec=900.0)
        assert issues == []
        assert payload is not None
        assert not payload.startswith(b"\xef\xbb\xbf")
        assert len(payload) <= SHENGYU_MAX_REFERENCE_BYTES
        parsed = json.loads(payload.decode("utf-8"))
        assert len(parsed) == SHENGYU_MAX_NOTES
        assert set(parsed[0].keys()) == {"start", "end", "midi"}

    def test_20001_notes_and_overlap_boundaries_match_shengyu(self) -> None:
        too_many = [
            PitchNote(start=i * 0.01, end=i * 0.01 + 0.005, midi=60.0)
            for i in range(SHENGYU_MAX_NOTES + 1)
        ]
        issues, _ = validate_reference_notes(too_many, original_duration_sec=500.0)
        assert any(i.code == "REF_TOO_MANY_NOTES" for i in issues)

        # Overlap of 1e-7 fails; tiny float tolerance 1e-9 passes
        overlap_fail, _ = validate_reference_notes(
            [PitchNote(0.0, 1.0, 60.0), PitchNote(1.0 - 1e-7, 2.0, 62.0)],
            original_duration_sec=30.0,
        )
        assert any(i.code == "REF_NOTES_OVERLAP" for i in overlap_fail)

        # End boundary: duration + 0.05 passes, +0.051 fails
        ok_end, _ = validate_reference_notes([PitchNote(0.0, 30.05, 60.0)], 30.0)
        assert ok_end == []
        bad_end, _ = validate_reference_notes([PitchNote(0.0, 30.051, 60.0)], 30.0)
        assert any(i.code == "REF_TIME_OUT_OF_RANGE" for i in bad_end)

    def test_rejects_non_finite_or_out_of_range_midi(self) -> None:
        bad_notes = [
            PitchNote(0.0, 1.0, math.nan),
            PitchNote(1.0, 2.0, 128.0),
        ]
        issues, payload = validate_reference_notes(bad_notes, 30.0)
        assert payload is None
        assert len(issues) >= 2

    def test_serialize_compact_reference_sorts_by_start(self) -> None:
        raw = serialize_compact_reference([PitchNote(2.0, 3.0, 64.0), PitchNote(0.5, 1.5, 60.0)])
        parsed = json.loads(raw.decode("utf-8"))
        assert parsed[0]["start"] == 0.5
        assert parsed[1]["start"] == 2.0


class TestSuiteValidationAndReleaseGate:
    def test_hard_errors_block_publish_even_with_direct_all_or_force(self) -> None:
        orig = _probe(duration_sec=200.0)
        accomp = _probe(
            path="E:/work/accomp.mp3",
            duration_sec=200.30,  # diff 0.30 > 0.25s hard limit
            size_bytes=8_000_000,
        )
        report = validate_song_suite(
            original=orig,
            accompaniment=accomp,
            lrc_text="[00:01.00]Hello",
            reference_notes=[PitchNote(1.0, 2.0, 60.0)],
        )
        assert report.has_hard_errors is True
        assert any(e.code == "DURATION_MISMATCH" for e in report.hard_errors)
        assert report.can_publish(release_policy=ReleasePolicy.DIRECT_ALL, force=True) is False

    def test_over_15_minutes_is_hard_error_not_silently_cropped(self) -> None:
        orig = _probe(duration_sec=SHENGYU_MAX_DURATION_SEC + 0.5)
        accomp = _probe(duration_sec=SHENGYU_MAX_DURATION_SEC + 0.5)
        report = validate_song_suite(original=orig, accompaniment=accomp)
        assert any(e.code == "ORIGINAL_DURATION_TOO_LONG" for e in report.hard_errors)
        assert any("发布" in e.message_zh for e in report.hard_errors)

    def test_soft_review_flags_block_staging_default_but_allow_direct_or_force(self) -> None:
        orig = _probe(duration_sec=200.0)
        accomp = _probe(duration_sec=200.05)
        report = validate_song_suite(
            original=orig,
            accompaniment=accomp,
            lrc_text="[00:01.00]Hello",
            reference_notes=[PitchNote(1.0, 2.0, 60.0)],
            review_flags=(ReviewFlag.ASR_LYRICS_UNVERIFIED,),
        )
        assert report.has_hard_errors is False
        assert report.needs_review is True
        assert (
            report.can_publish(release_policy=ReleasePolicy.STAGING_DEFAULT, force=False)
            is False
        )
        assert report.can_publish(release_policy=ReleasePolicy.STAGING_DEFAULT, force=True) is True
        assert report.can_publish(release_policy=ReleasePolicy.DIRECT_ALL, force=False) is True
