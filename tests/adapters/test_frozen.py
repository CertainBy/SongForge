"""Packaging contracts shared by the console helper, Whisper and source mode."""

import os
import runpy
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from songforge.adapters import _whisper_child, asr, ffmpeg, gpu


@pytest.mark.parametrize("folder", ["Input", "Vocals", "Output", "Config", "Review", "Models"])
def test_rebuilding_portable_never_cleans_user_data(tmp_path, monkeypatch, folder):
    builder = Path(__file__).resolve().parents[2] / "packaging" / "build_portable.py"
    package = runpy.run_path(str(builder))["build_portable"]
    data = tmp_path / "SongForge" / folder / "sentinel"
    data.parent.mkdir(parents=True)
    data.write_bytes(b"keep")
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: pytest.fail("ran PyInstaller"))
    with pytest.raises(RuntimeError, match=folder):
        package(output_dir=tmp_path)
    assert data.read_bytes() == b"keep"


def test_unverified_ffmpeg_archive_is_rejected_before_extraction(tmp_path, monkeypatch):
    builder = Path(__file__).resolve().parents[2] / "packaging" / "build_portable.py"
    install = runpy.run_path(str(builder))["install_lgpl_ffmpeg"]
    archive = tmp_path / "ffmpeg.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("ffmpeg/bin/ffmpeg.exe", b"wrong")
        zf.writestr("ffmpeg/bin/ffprobe.exe", b"wrong")
        zf.writestr("ffmpeg/LICENSE.txt", b"wrong")
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: pytest.fail("ran unverified exe"))
    with pytest.raises(RuntimeError, match="SHA-256"):
        install(archive, tmp_path / "bin")
    assert not (tmp_path / "bin" / "ffmpeg.exe").exists()


def test_portable_distribution_rejects_model_cache_and_bundled_voc_ft(tmp_path):
    builder = Path(__file__).resolve().parents[2] / "packaging" / "build_portable.py"
    check = runpy.run_path(str(builder))["check_model_distribution"]
    models = tmp_path / "Models"
    models.mkdir()
    check(tmp_path)
    copied = tmp_path / "UVR-MDX-NET-Voc_FT.onnx"
    copied.write_bytes(b"test")
    with pytest.raises(RuntimeError, match="MDX"):
        check(tmp_path)
    copied.rename(models / "other.onnx")
    with pytest.raises(RuntimeError, match="Models"):
        check(tmp_path)


def test_portable_distribution_rejects_gpl_modules_and_missing_notices(tmp_path):
    builder = Path(__file__).resolve().parents[2] / "packaging" / "build_portable.py"
    check = runpy.run_path(str(builder))["check_license_distribution"]

    (tmp_path / "THIRD_PARTY_LICENSES.md").write_text("ok", encoding="utf8")
    (tmp_path / "Runtime" / "ffmpeg" / "bin").mkdir(parents=True)
    (tmp_path / "Runtime" / "ffmpeg" / "bin" / "LICENSE.txt").write_text("lgpl", encoding="utf8")
    (tmp_path / "LICENSES").mkdir()
    (tmp_path / "LICENSES" / "LGPL-3.0.txt").write_text("lgpl3", encoding="utf8")
    with pytest.raises(RuntimeError, match="GPL-3.0.txt"):
        check(tmp_path)

    (tmp_path / "LICENSES" / "GPL-3.0.txt").write_text("gpl3", encoding="utf8")
    check(tmp_path)

    vk = tmp_path / "_internal" / "PySide6" / "Qt6VirtualKeyboard.dll"
    vk.parent.mkdir(parents=True)
    vk.write_bytes(b"dll")
    with pytest.raises(RuntimeError, match="GPL-only Qt"):
        check(tmp_path)
    vk.unlink()

    mutagen_pkg = tmp_path / "_internal" / "mutagen" / "__init__.py"
    mutagen_pkg.parent.mkdir(parents=True)
    mutagen_pkg.write_text("", encoding="utf8")
    with pytest.raises(RuntimeError, match="mutagen"):
        check(tmp_path)


@pytest.mark.parametrize("frozen", [False, True])
def test_whisper_command_keeps_paths_and_uses_correct_entry(monkeypatch, tmp_path, frozen):
    helper = tmp_path / "绿色 目录" / "SongForgeWorker.exe"
    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    monkeypatch.setattr(sys, "executable", str(helper))
    paths = [tmp_path / n for n in ("模型 one.bin", "runtime.zip", "Band - It's me.flac")]
    device = gpu.Device("vulkan", 1, "AMD Radeon RX 9070 XT")
    called = []

    class Child:
        returncode = 0

        def __init__(self, cmd, **opts):
            called.append(cmd)
            env = opts["env"]
            for name in ("COOPMAT", "F16", "FUSION"):
                assert env[f"GGML_VK_DISABLE_{name}"] == "1"
            assert env["GGML_VK_VISIBLE_DEVICES"] == "1"
            folder = Path(cmd[-2])
            assert folder.parent == tmp_path
            (folder / "segments.json").write_text('[[5,"line"]]', encoding="utf8")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def poll(self):
            return self.returncode

        def communicate(self, timeout):
            return None, b"ggml_vulkan: 0 = AMD Radeon RX 9070 XT (AMD)\nusing Vulkan0 backend"

    monkeypatch.setattr(asr.subprocess, "Popen", Child)
    result = asr._transcribe(paths[2], paths[0], paths[1], device, tmp_path, lambda: None, 1)
    prefix = ["--whisper-child"] if frozen else ["-m", "songforge.adapters._whisper_child"]
    assert called == [[str(helper), *prefix, *map(str, paths), called[0][-2], "vulkan"]]
    assert result.lyrics == "[00:00.05]line"
    assert not list(tmp_path.iterdir())


def test_whisper_main_accepts_explicit_arguments_and_sys_argv(monkeypatch):
    args = ["model", "package", "人 声.flac", "work", "cpu"]
    seen = []
    monkeypatch.setattr(_whisper_child, "run", lambda *values: seen.append(list(values)))
    monkeypatch.setattr(sys, "argv", ["worker", *args])
    assert _whisper_child.main() == 0
    assert _whisper_child.main([*args[:-1], "vulkan"]) == 0
    assert seen == [args, [*args[:-1], "vulkan"]]
    with pytest.raises(ValueError):
        _whisper_child.main([])


def test_frozen_tools_prioritize_runtime_over_cwd_and_environment(tmp_path, monkeypatch):
    root = tmp_path / "中文 绿色版"
    external = tmp_path / "external"
    bundled = root / "Runtime/ffmpeg/bin"
    suffix = ".exe" if os.name == "nt" else ""
    for folder in (bundled, external):
        folder.mkdir(parents=True)
        for name in ("ffmpeg", "ffprobe"):
            (folder / (name + suffix)).touch()
    monkeypatch.chdir(external)
    monkeypatch.setenv("SONGFORGE_FFMPEG_DIR", str(external))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(root / "SongForgeWorker.exe"))
    assert ffmpeg.discover_tools() == ffmpeg.discover_tools(root)
    assert ffmpeg.discover_tools().ffmpeg.parent == bundled
    assert ffmpeg.discover_tools().ffprobe.parent == bundled
