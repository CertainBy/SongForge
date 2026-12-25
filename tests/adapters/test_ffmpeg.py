import os
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from songforge.adapters import ffmpeg


@pytest.fixture
def tools():
    try:
        return ffmpeg.discover_tools()
    except ffmpeg.AudioError:
        pytest.skip("integration requires ffmpeg + ffprobe")


def wav(path: Path):
    with wave.open(str(path), "wb") as file:
        file.setparams((1, 2, 16000, 16000, "NONE", ""))
        file.writeframes(b"\x01\x00" * 16000)
    return path


def test_bundled_precedence(tmp_path, monkeypatch):
    for folder in (tmp_path / "Runtime/ffmpeg/bin", tmp_path / "custom"):
        folder.mkdir(parents=True)
        for tool in ("ffmpeg", "ffprobe"):
            (folder / (tool + (".exe" if os.name == "nt" else ""))).touch()
    monkeypatch.setenv("SONGFORGE_FFMPEG_DIR", str(tmp_path / "custom"))
    assert ffmpeg.discover_tools(tmp_path).ffprobe.parent == tmp_path / "Runtime/ffmpeg/bin"


def test_missing_pair(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "is_file", lambda _: False)
    monkeypatch.setattr(ffmpeg.shutil, "which", lambda _: None)
    with pytest.raises(ffmpeg.AudioError, match="ffprobe"):
        ffmpeg.discover_tools(tmp_path)


@pytest.mark.parametrize(("suffix", "codec"), [("flac", "flac"), ("mp3", "mp3")])
def test_roundtrip_readonly(tmp_path, tools, suffix, codec):
    src = wav(tmp_path / "歌手 - It's Rock.wav")
    original = src.read_bytes()
    info = ffmpeg.probe_audio(src, tools=tools)
    assert (info.metadata.artist, info.metadata.title) == ("歌手", "It's Rock")
    assert (info.codec, info.channels, info.sample_rate) == ("pcm_s16le", 1, 16000)
    target = tmp_path / f"staged/song.{suffix}"
    output = ffmpeg.transcode_audio(src, target, tools=tools)
    assert output.codec == codec and output.duration_sec == pytest.approx(1, abs=0.0001)
    assert output.size_bytes == target.stat().st_size
    assert output.path == str(target)
    with pytest.raises(FileExistsError):
        ffmpeg.transcode_audio(src, src)
    with pytest.raises(FileExistsError):
        ffmpeg.transcode_audio(src, target)
    assert src.read_bytes() == original


@pytest.mark.parametrize("cover", ["png", "mjpeg"])
def test_embedded_art_does_not_own_timeline(tmp_path, tools, cover):
    song = tmp_path / "unknown.mp3"
    subprocess.run(
        [
            tools.ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=duration=2",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=32x32:r=1:d=1",
            "-map",
            "0:a",
            "-map",
            "1:v",
            "-c:a",
            "libmp3lame",
            "-c:v",
            cover,
            "-disposition:v",
            "attached_pic",
            "-metadata",
            "title=Track",
            "-metadata",
            "artist=Band",
            "-metadata",
            "album=Album",
            song,
        ],
        check=True,
    )
    info = ffmpeg.probe_audio(song, tools=tools)
    assert (info.codec, info.sample_rate, info.duration_sec) == ("mp3", 44100, 2)
    assert (info.metadata.artist, info.metadata.title, info.metadata.album) == (
        "Band",
        "Track",
        "Album",
    )


def test_bad_duration_removes_stage(tmp_path, tools):
    src = wav(tmp_path / "a.wav")
    target = tmp_path / "new.flac"
    with pytest.raises(ffmpeg.AudioError, match="0.25"):
        ffmpeg.transcode_audio(src, target, tools=tools, reference_duration=1.251)
    assert list(tmp_path.iterdir()) == [src]
    ffmpeg.transcode_audio(src, target, tools=tools, reference_duration=1.25)


def test_decode_error(tmp_path, tools):
    src = tmp_path / "bad.mp3"
    src.write_bytes(b"invalid")
    with pytest.raises(ffmpeg.AudioError):
        ffmpeg.probe_audio(src, tools=tools)


def test_mp3_with_trailing_data_after_id3v1_still_decodes(tmp_path, tools):
    clean = tmp_path / "clean.mp3"
    subprocess.run(
        [
            tools.ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=duration=2",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "320k",
            clean,
        ],
        check=True,
    )
    trailing = tmp_path / "Artist - Trailing.mp3"
    # ID3v1 tag followed by non-audio bytes containing accidental MPEG syncwords (0xFF 0xF*)
    fake_tail = b"TAG" + b"\x00" * 125 + (b"\x12\x34\xff\xfb\x90\x00\xab\xcd" * 256)
    trailing.write_bytes(clean.read_bytes() + fake_tail)

    info = ffmpeg.probe_audio(trailing, tools=tools)
    assert info.codec == "mp3"
    assert info.duration_sec == pytest.approx(2.0, abs=0.01)
    pcm = ffmpeg.decode_stereo_f32(tools, trailing, 44100)
    assert len(pcm) == 44100 * 2 * 8
    out = ffmpeg.transcode_audio(trailing, tmp_path / "out.mp3", tools=tools)
    assert out.duration_sec == pytest.approx(2.0, abs=0.01)


def test_blocked_decoder_pipe_times_out_without_blocking_next_file(monkeypatch, tmp_path):
    command = [sys.executable, "-c", "import time; time.sleep(30)"]
    monkeypatch.setattr(ffmpeg, "_input", lambda *_: command)
    monkeypatch.setattr(ffmpeg, "_DECODE_TIMEOUT", 0.2)
    with pytest.raises(ffmpeg.AudioTimeout, match="超时"):
        ffmpeg._decoded_seconds(None, tmp_path / "bad.wav", 44100)
    with pytest.raises(ffmpeg.AudioTimeout, match="超时"):
        ffmpeg.decode_stereo_f32(None, tmp_path / "bad.wav", 44100)
    assert ffmpeg._run([sys.executable, "-c", "print(7)"], timeout=5).strip() == b"7"


def test_flac_downgrade_only_for_backing(tmp_path, tools, monkeypatch):
    samples = np.random.default_rng(42).uniform(-0.1, 0.1, (44100, 2))
    path = tmp_path / "voice.wav"
    sf.write(path, samples, 44100, subtype="PCM_24")
    monkeypatch.setattr(ffmpeg, "SHENGYU_MAX_TRACK_BYTES", 80000)
    with pytest.raises(ffmpeg.TrackTooLarge):
        ffmpeg.transcode_audio(path, tmp_path / "voice.flac", tools=tools)
    target = tmp_path / "test_伴奏.flac"
    result = ffmpeg.encode_accompaniment(path, target, tools=tools, reference_duration=1)
    assert result.codec == "mp3" and not target.exists()
    assert Path(result.path) == target.with_suffix(".mp3")


@pytest.mark.parametrize("suffix", [".flac", ".mp3"])
def test_encoder_preserves_leading_silence_and_impulse(tmp_path, tools, suffix):
    samples = np.zeros(44100)
    samples[17533] = 0.9
    path = tmp_path / "impulse.wav"
    sf.write(path, samples, 44100)
    result = ffmpeg.transcode_audio(path, tmp_path / ("export" + suffix), tools=tools)
    actual, rate = sf.read(result.path)
    assert rate == 44100 and len(actual) == len(samples)
    assert np.argmax(np.abs(actual)) == 17533


@pytest.mark.parametrize(
    ("name", "codec"),
    [
        ("tag.mp3", ["-c:a", "libmp3lame"]),
        ("tag.flac", ["-c:a", "flac"]),
        ("tag.m4a", ["-c:a", "aac"]),
        ("tag.ogg", ["-c:a", "libvorbis"]),
        ("tag.opus", ["-c:a", "libopus"]),
        ("tag.wav", ["-c:a", "pcm_s16le"]),
    ],
)
def test_ffprobe_reads_utf8_tags_from_format_and_stream(tmp_path, tools, name, codec):
    song = tmp_path / name
    subprocess.run(
        [
            tools.ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=duration=1",
            *codec,
            "-metadata",
            "TITLE=晴天",
            "-metadata",
            "ARTIST=周杰伦",
            "-metadata",
            "ALBUM=叶惠美",
            song,
        ],
        check=True,
    )
    info = ffmpeg.probe_audio(song, tools=tools)
    assert (info.metadata.artist, info.metadata.title, info.metadata.album) == (
        "周杰伦",
        "晴天",
        "叶惠美",
    )
