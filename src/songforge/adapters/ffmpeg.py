"""Read-only inspection and verified local transcodes for worker staging paths."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import Future
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Thread

from songforge.domain.models import AudioProbeInfo, SongMetadata
from songforge.domain.shengyu import (
    SHENGYU_MAX_DURATION_DIFF_SEC,
    SHENGYU_MAX_DURATION_SEC,
    SHENGYU_MAX_TRACK_BYTES,
)

_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DECODE_TIMEOUT = 90


class AudioError(RuntimeError):
    """Local audio, toolchain or post-encoding validation failed."""


class AudioTimeout(AudioError):
    """The media tool did not finish or close its output pipe."""


class TrackTooLarge(AudioError):
    """The chosen encoding cannot fit Shengyu's per-track size budget."""


@dataclass(frozen=True, slots=True)
class Tools:
    ffmpeg: Path
    ffprobe: Path


@dataclass(frozen=True, slots=True)
class ProbedAudio(AudioProbeInfo):
    metadata: SongMetadata


def discover_tools(root: Path | None = None) -> Tools:
    """Use matching binaries from one directory. SONGFORGE_FFMPEG_DIR points to bin."""
    app_root = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path.cwd()
    primary = root or app_root
    folders = [primary / "Runtime/ffmpeg/bin"]
    for key in ("SONGFORGE_FFMPEG_DIR", "FFMPEG_BIN", "FFMPEG_PATH"):
        if value := os.environ.get(key):
            path = Path(value)
            folders.append(path.parent if path.is_file() else path)
    if exe := shutil.which("ffmpeg"):
        folders.append(Path(exe).parent)
    for fallback_root in (app_root, Path(__file__).resolve().parents[3]):
        candidate = fallback_root / "Runtime/ffmpeg/bin"
        if candidate not in folders:
            folders.append(candidate)
    suffix = ".exe" if os.name == "nt" else ""
    for folder in folders:
        pair = Tools(*(folder.resolve() / f"{name}{suffix}" for name in ("ffmpeg", "ffprobe")))
        if pair.ffmpeg.is_file() and pair.ffprobe.is_file():
            return pair
    raise AudioError(
        "未找到配套的 FFmpeg 和 ffprobe，请确认 Runtime/ffmpeg/bin 目录完整，"
        "或通过系统 PATH / SONGFORGE_FFMPEG_DIR 指定。"
    )


def _bounded_io(command, read, timeout, *, stderr=subprocess.PIPE):
    # A stalled Windows decoder can leave a pipe open even after termination.
    # Bound the entire read and process cleanup, not only the final wait().
    proc = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=stderr,
        creationflags=_FLAGS,
    )
    result = Future()

    def consume():
        try:
            with proc:
                data = read(proc)
        except Exception as exc:
            result.set_exception(exc)
        else:
            result.set_result(data)

    Thread(target=consume, name="songforge-media-io", daemon=True).start()
    try:
        return result.result(timeout=timeout)
    except TimeoutError as exc:
        proc.kill()
        raise AudioTimeout(f"音频工具超时（{timeout} 秒），请检查文件与 FFmpeg") from exc


def _run(command, *, timeout=180):
    def capture(proc):
        out, errors = proc.communicate()
        if proc.returncode:
            raise AudioError(errors.decode("utf8", "replace").strip()[-600:] or "音频处理失败")
        return out

    return _bounded_io(command, capture, timeout)


def _input(tools: Tools, path: Path):
    # Omit -xerror: real-world MP3s often carry trailing non-audio bytes after ID3v1
    # (triggering benign mp3float "Header missing" warnings) while all audio frames
    # decode cleanly. Fatal decode failures still exit non-zero or yield zero samples.
    return [
        tools.ffmpeg,
        "-nostdin",
        "-v",
        "error",
        "-protocol_whitelist",
        "file,pipe",
        "-i",
        path,
        "-map",
        "0:a:0",
        "-vn",
        "-sn",
        "-dn",
        "-af",
        "asetpts=N/SR/TB",
    ]


def decode_stereo_f32(tools: Tools, path: Path, rate: int) -> bytes:
    return _run(
        [*_input(tools, path.resolve()), "-ac", "2", "-ar", str(rate), "-f", "f32le", "pipe:1"],
        timeout=_DECODE_TIMEOUT,
    )


def decode_audition(tools: Tools, path: Path, target: Path, rate: int, cancelled) -> None:
    """Stream signed stereo PCM into a fresh Worker scratch file, never into JSONL."""
    command = [
        *_input(tools, path.resolve()), "-ac", "2", "-ar", str(rate), "-f", "s16le", "pipe:1"
    ]
    with target.open("xb") as output, subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL,
        creationflags=_FLAGS,
    ) as proc:
        try:
            for _ in range(_DECODE_TIMEOUT * 10):
                if cancelled.wait(0.1):
                    return
                if proc.poll() is not None:
                    if proc.returncode or not output.tell() or output.tell() % 4:
                        raise AudioError("试听音频解码失败")
                    return
            raise AudioTimeout("试听解码超时")
        finally:
            if proc.poll() is None:
                proc.kill()


def _decoded_seconds(tools: Tools, path: Path, rate: int) -> float:
    # Count actual samples after gapless trimming, independent of container/tag duration.
    command = [*_input(tools, path), "-ac", "1", "-f", "s16le", "pipe:1"]

    def count(proc):
        assert proc.stdout
        length = 0
        while block := proc.stdout.read(256 * 1024):
            length += len(block)
        if proc.wait() or not length:
            raise AudioError(f"音频解码失败或无有效采样：{path.name}")
        return length / (rate * 2)

    return _bounded_io(command, count, _DECODE_TIMEOUT, stderr=subprocess.DEVNULL)


def _metadata(path: Path, duration: float, *tag_maps: dict[str, object]) -> SongMetadata:
    tags: dict[str, str] = {}
    for raw in tag_maps:
        if not isinstance(raw, dict):
            continue
        for key, value in raw.items():
            norm = str(key).strip().casefold()
            text = str(value[0] if isinstance(value, list) and value else value).strip()
            if norm and text and norm not in tags:
                tags[norm] = text

    artist, sep, title = path.stem.partition(" - ")
    return SongMetadata(
        tags.get("artist") or (artist if sep else ""),
        tags.get("title") or (title if sep else artist),
        tags.get("album", ""),
        duration,
        path.name,
    )


def probe_audio(path: str | Path, *, tools: Tools | None = None) -> ProbedAudio:
    """Return AudioProbeInfo with metadata. The first audio stream owns the timeline."""
    tools = tools or discover_tools()
    source = Path(path).resolve(strict=True)
    data = json.loads(
        _run(
            [
                tools.ffprobe,
                "-v",
                "error",
                "-protocol_whitelist",
                "file,pipe",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=codec_name,sample_rate,channels:stream_tags:format=format_name:format_tags",
                "-of",
                "json",
                source,
            ],
            timeout=30,
        )
    )
    if not data.get("streams"):
        raise AudioError("无可用音频流")
    stream = data["streams"][0]
    rate = int(stream.get("sample_rate", 0))
    channels = int(stream.get("channels", 0))
    if rate <= 0 or channels <= 0:
        raise AudioError("无效的采样率或声道数")
    duration = _decoded_seconds(tools, source, rate)
    fmt = data["format"]
    return ProbedAudio(
        str(source),
        source.suffix.lower().lstrip("."),
        fmt["format_name"],
        stream["codec_name"],
        rate,
        channels,
        duration,
        source.stat().st_size,
        _metadata(source, duration, fmt.get("tags", {}), stream.get("tags", {})),
    )


def transcode_audio(
    source: str | Path,
    destination: str | Path,
    *,
    reference_duration: float | None = None,
    tools: Tools | None = None,
) -> ProbedAudio:
    """Encode .mp3 at 320 kb/s or .flac at 24-bit. Requires a fresh destination.

    The worker owns release/replacement. A failed encode or validation leaves no final file.
    """
    tools = tools or discover_tools()
    target = Path(destination).absolute()
    if target.exists() or target.is_symlink():
        raise FileExistsError(target)
    fmt = target.suffix.lower()
    if fmt not in {".mp3", ".flac"}:
        raise ValueError("仅支持 .mp3 或 .flac")
    info = probe_audio(source, tools=tools)
    duration = info.duration_sec if reference_duration is None else reference_duration
    if (
        not math.isfinite(duration)
        or not 0 < duration <= SHENGYU_MAX_DURATION_SEC
        or (info.duration_sec > SHENGYU_MAX_DURATION_SEC)
    ):
        raise AudioError("原始时长无效或超过 900 秒，无法发布")
    codec = ["-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24"]
    if fmt == ".mp3":
        codec = ["-c:a", "libmp3lame", "-b:a", "320k", "-write_xing", "1"]
        if info.sample_rate not in (32000, 44100, 48000):
            codec.extend(["-ar", "44100"])
        if info.channels > 2:
            codec.extend(["-ac", "2"])
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".encode-") as tmp:
        stage = Path(tmp) / target.name
        _run(
            [
                *_input(tools, Path(info.path)),
                "-map_metadata",
                "-1",
                "-map_chapters",
                "-1",
                *codec,
                stage,
            ]
        )
        result = probe_audio(stage, tools=tools)
        if result.duration_sec > SHENGYU_MAX_DURATION_SEC or (
            abs(result.duration_sec - duration) > SHENGYU_MAX_DURATION_DIFF_SEC
        ):
            raise AudioError("成品解码时长超过 900 秒或与原唱相差超过 0.25 秒")
        if result.size_bytes > SHENGYU_MAX_TRACK_BYTES:
            raise TrackTooLarge("成品超过 80 MiB，请改用 320k MP3")
        if os.name == "nt":
            stage.rename(target)  # Windows rename refuses to replace an existing file.
        else:
            os.link(stage, target)
    return replace(result, path=str(target))


def encode_accompaniment(
    source: str | Path,
    destination: str | Path,
    *,
    reference_duration: float,
    tools: Tools | None = None,
) -> ProbedAudio:
    """Only the accompaniment can downgrade from FLAC. Use result.path for publication."""
    try:
        return transcode_audio(
            source, destination, reference_duration=reference_duration, tools=tools
        )
    except TrackTooLarge:
        target = Path(destination)
        if target.suffix.lower() != ".flac":
            raise
        return transcode_audio(
            source, target.with_suffix(".mp3"), reference_duration=reference_duration, tools=tools
        )
