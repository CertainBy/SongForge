"""Native-rate input decoding, overlapping spectral inference and aligned stem encoding."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import onnxruntime as ort
import soundfile as sf
from scipy import signal

from songforge.adapters import ffmpeg, gpu
from songforge.domain.models import AccompanimentFormat, SeparationProfile
from songforge.domain.protocol import WorkerSettings
from songforge.domain.workspace import managed_child

log = logging.getLogger(__name__)
RATE = 44100


@dataclass(frozen=True)
class Separation:
    vocals: Path
    backing: Path
    device: gpu.Device
    voice_gain: float
    backing_gain: float


def _infer(session, block, mdx):
    n, hop, bins = (7680, 1024, 3072) if mdx else (2048, 441, 1025)
    opts = dict(nperseg=n, noverlap=n - hop, window="hann")
    spec = signal.stft(block, **opts, boundary="even", padded=False)[2] * (n / 2)
    planes = np.stack((spec.real, spec.imag), 1).reshape(1, 4, n // 2 + 1, -1)[:, :, :bins]
    if mdx:
        planes[:, :, :3] = 0
    inp = session.get_inputs()[0]
    tensor = np.ascontiguousarray(planes, np.float16 if "float16" in inp.type else np.float32)
    y = session.run(None, {inp.name: tensor})[0].astype(np.float32)[0]
    z = y[0::2] + 1j * y[1::2]
    if mdx:
        z = np.pad(z, ((0, 0), (0, n // 2 + 1 - bins), (0, 0)))
    return signal.istft(z / (n / 2), **opts)[1]


def _windows(session, x, mdx, progress):
    width = 255 * 1024 if mdx else 352800
    step = width // 2
    w = np.ones(width, dtype=np.float32)
    edge = width // 10
    w[:edge] = np.linspace(0, 1, edge)
    w[-edge:] = w[:edge][::-1]
    count = x.shape[1]
    mix = np.pad(x, ((0, 0), (step, width)), mode="reflect")
    acc = np.zeros_like(mix)
    weights = np.zeros(mix.shape[-1], np.float32)
    for i in range(0, count + step, step):
        sl = slice(i, i + width)
        progress(i / (count + step))
        out = _infer(session, mix[:, sl], mdx)
        if not np.isfinite(out).all():
            raise ValueError("nonfinite prediction")
        acc[:, sl] += out * w
        weights[sl] += w
    progress(1.0)
    return acc[:, step : step + count] / weights[step : step + count]


def _predict(model, device, x, mdx, progress):
    opts = ort.SessionOptions()
    opts.enable_mem_pattern = False
    opts.intra_op_num_threads = 12
    opts.log_severity_level = 3
    session = ort.InferenceSession(str(model), opts, providers=device.ort_providers())
    session.disable_fallback()
    if device.backend == "directml" and "DmlExecutionProvider" not in session.get_providers():
        raise RuntimeError("DirectML 初始化失败")
    return _windows(session, x, mdx, progress)


def _load(source: Path, tools: ffmpeg.Tools):
    # FFmpeg also handles AAC, embedded artwork and sources with >2 channels.
    raw = ffmpeg.decode_stereo_f32(tools, source, RATE)
    if not raw:
        raise ffmpeg.AudioError("无法解码分离输入")
    x = np.frombuffer(raw, np.float32).reshape(-1, 2).T
    if not np.isfinite(x).all() or x.shape[1] > RATE * 900:
        raise ffmpeg.AudioError("分离输入无效")
    return x


def _write_flac(path, samples):
    gain = min(1.0, 0.9999 / max(1e-9, float(np.max(np.abs(samples)))))
    sf.write(path, (samples * gain).T, RATE, format="FLAC", subtype="PCM_24")
    if sf.info(path).frames != samples.shape[-1]:
        raise ffmpeg.AudioError("分离后帧数变化")
    return gain


def separate(
    source: Path,
    model: Path,
    vocals: Path,
    backing: Path,
    settings: WorkerSettings,
    *,
    duration: float,
    tools: ffmpeg.Tools,
    progress=lambda _: None,
) -> Separation:
    """Both paths must be fresh. A progress callback may raise Cancelled at any window."""
    if vocals.exists() or backing.exists():
        raise FileExistsError("分离目标已存在")
    if not 0 < duration <= 900:
        raise ffmpeg.AudioError("分离时长超限")
    progress(0)
    x = _load(source, tools)
    mdx = settings.separation_profile == SeparationProfile.FAST_GPU
    device = gpu.select_device(
        "directml", preferred=settings.preferred_gpu, force_cpu=settings.force_cpu
    )
    try:
        voice = _predict(model, device, x, mdx, progress)
    except Exception as exc:
        from concurrent.futures import CancelledError

        if isinstance(exc, CancelledError) or device.backend == "cpu":
            raise
        log.warning("DirectML 分离失败，切换 CPU", exc_info=True)
        device = gpu.select_device("cpu")
        progress(0)
        voice = _predict(model, device, x, mdx, progress)
    if voice.shape != x.shape:
        raise ffmpeg.AudioError("分离时间轴错误")
    # Recheck the destinations after the potentially long inference step.
    managed_child(vocals.parent, vocals.name)
    managed_child(backing.parent, backing.name)
    vocals.parent.mkdir(parents=True, exist_ok=True)
    backing.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=backing.parent) as tmp:
        root = Path(tmp)
        v = root / "vocals.flac"
        a = root / "accompaniment.flac"
        vg = _write_flac(v, voice)
        ag = _write_flac(a, x - voice * (1.021 if mdx else 1))
        progress(1.0)
        if (
            settings.accompaniment_format == AccompanimentFormat.FLAC
            and a.stat().st_size <= ffmpeg.SHENGYU_MAX_TRACK_BYTES
        ):
            final = backing.with_suffix(".flac")
            if final.exists():
                raise FileExistsError(final)
            a.rename(final)
        else:
            info = ffmpeg.transcode_audio(
                a, backing.with_suffix(".mp3"), reference_duration=duration, tools=tools
            )
            final = Path(info.path)
        try:
            v.rename(vocals)
        except OSError:
            final.unlink()
            raise
    return Separation(vocals, final, device, vg, ag)
