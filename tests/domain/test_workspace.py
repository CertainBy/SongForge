"""Tests for portable directory layout and internal-path loop exclusion."""

from __future__ import annotations

from pathlib import Path

from songforge.domain.workspace import PortableWorkspace


def test_excludes_managed_output_and_internal_directories_from_external_drops(
    tmp_path: Path,
) -> None:
    ws = PortableWorkspace(tmp_path)
    ws.ensure_directories()

    assert ws.is_excluded_input_path(ws.output_dir / "B0001" / "Song" / "Song.mp3") is True
    assert ws.is_excluded_input_path(ws.review_dir / "s1" / "Song.mp3") is True
    assert ws.is_excluded_input_path(ws.vocals_dir / "s1" / "rev1.flac") is True
    assert ws.is_excluded_input_path(ws.work_dir / "tmp.mp3") is True
    assert ws.is_excluded_input_path(ws.archive_dir / "old.mp3") is True
    assert ws.is_excluded_input_path(ws.cache_dir / "cached.wav") is True
    assert ws.is_excluded_input_path(ws.models_dir / "model.onnx") is True

    # Input/ and external media folders are allowed!
    assert ws.is_excluded_input_path(ws.input_dir / "Bon Jovi - It's My Life.mp3") is False
    external = tmp_path.parent / "ExternalMusic" / "Linkin Park - In the End.mp3"
    assert ws.is_excluded_input_path(external) is False
