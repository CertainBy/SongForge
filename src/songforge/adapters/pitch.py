"""SwiftF0 with aligned context windows; merge frames before monophonic segmentation."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import onnxruntime as ort
import soundfile as sf
from scipy.signal import resample_poly

from songforge.adapters.catalog import SWIFT
from songforge.domain.models import PitchMetrics, PitchNote, ReviewFlag
from songforge.domain.shengyu import validate_reference_notes

SR = 16000
HOP = 256
WINDOW = 1875


@dataclass(frozen=True)
class PitchResult:
    notes: list[PitchNote]
    metrics: PitchMetrics
    flags: tuple[ReviewFlag, ...]
    octave_rate: float = 0.0


def _frames(session, x, progress, window=WINDOW):
    """Keep 11 context frames to the left, 10 to the right per SwiftF0 0.3.0."""
    frames = len(x) // HOP
    freq = np.empty(frames)
    conf = np.empty(frames)
    for i in range(0, frames, window):
        progress(i / frames)
        end = min(i + window, frames)
        start = max(0, i - 11)
        audio = x[start * HOP : (end + 10) * HOP]
        pitch, score = session.run(
            ["pitch", "confidence"],
            {
                "audio": audio[None, :],
                "fmin": np.asarray(65, np.float32),
                "fmax": np.asarray(1100, np.float32),
            },
        )
        take = slice(i - start, end - start)
        freq[i:end] = pitch[0, take]
        conf[i:end] = score[0, take]
    progress(1.0)
    if not np.isfinite(freq).all() or not np.isfinite(conf).all():
        raise ValueError("音高模型返回无效数值")
    return freq, conf


def _notes_for(time, midi, conf, rms, duration, minimum, span=0.10, check=lambda: None):
    # Group stable runs relative to a moving median to tolerate natural vibrato.
    dt = time[1]
    active = rms >= 0.012
    ok = active & (conf >= minimum) & (midi >= 36) & (midi <= 84) & np.isfinite(midi)
    rows = []
    used = np.zeros(len(ok), bool)
    start = None
    for i in range(len(ok) + 1):
        if i % 256 == 0:
            check()
        valid = i < len(ok) and ok[i]
        if start is not None and (
            not valid or abs(midi[i] - np.median(midi[max(i - 7, start) : i])) > 0.85
        ):
            mid = np.median(midi[start:i])
            if (i - start) * dt >= span and np.percentile(abs(midi[start:i] - mid), 90) <= 0.85:
                rows.append(
                    dict(
                        start=round(max(0.0, float(time[start] - dt / 2)), 4),
                        end=round(min(duration, float(time[i - 1] + dt / 2)), 4),
                        midi=round(float(mid), 3),
                    )
                )
                used[start:i] = True
            start = None
        if valid and start is None:
            start = i
    voiced = sum(row["end"] - row["start"] for row in rows)
    diffs = [
        abs(p["midi"] - q["midi"])
        for p, q in zip(rows, rows[1:], strict=False)
        if q["start"] - p["end"] <= 0.150001
    ]
    stats = dict(
        min_conf=minimum,
        count=len(rows),
        voiced_seconds=voiced,
        coverage=voiced / duration,
        active_coverage=voiced / max(0.001, active.sum() * dt),
        stability=float(used.sum() / max(1, ok.sum())),
        confidence=float(conf[used].mean()) if used.any() else 0,
        octave=sum(11 <= diff <= 13 for diff in diffs),
        neighbors=len(diffs),
    )
    return rows, stats


def _result(notes, stats, duration):
    flags = []
    octave = stats["octave"] / max(1, stats["neighbors"])
    if (
        stats["voiced_seconds"] < min(8, max(2, duration * 0.1))
        or stats["coverage"] < 0.25
        or stats["active_coverage"] < 0.35
    ):
        flags.append(ReviewFlag.PITCH_LOW_COVERAGE)
    if stats["stability"] < 0.6 or (stats["neighbors"] >= 30 and octave > 0.03):
        flags.append(ReviewFlag.PITCH_UNSTABLE)
    if stats["confidence"] < 0.84:
        flags.append(ReviewFlag.PITCH_LOW_CONFIDENCE)
    if not notes:
        flags.append(ReviewFlag.PITCH_EXTRACTION_FAILED)
    elif issues := validate_reference_notes(notes, duration)[0]:
        raise ValueError(issues[0].message_zh)
    metrics = PitchMetrics(
        float(stats["voiced_seconds"]),
        float(stats["coverage"]),
        float(stats["active_coverage"]),
        float(stats["stability"]),
        float(stats["confidence"]),
        len(notes),
        SWIFT.model_id,
        not flags,
    )
    return PitchResult(notes, metrics, tuple(flags), octave)


def extract_pitch(vocals: Path, model: Path, *, progress=lambda _: None) -> PitchResult:
    progress(0.0)
    x, sr = sf.read(vocals, dtype="float32", always_2d=True)
    duration = len(x) / sr
    mono = x.mean(1)
    del x
    audio = np.ascontiguousarray(resample_poly(mono, SR, sr), np.float32)
    if len(audio) < 2 * HOP:
        audio = np.pad(audio, (0, 2 * HOP - len(audio)))
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 4
    session = ort.InferenceSession(str(model), opts, providers=["CPUExecutionProvider"])
    f, c = _frames(session, audio, lambda v: progress(v * 0.8))
    n = len(f)
    c[np.abs(audio[: n * HOP].reshape(n, HOP)).max(1) < 0.001] = 0
    windows = np.lib.stride_tricks.sliding_window_view(np.pad(audio, 512), 1024)[::HOP][:n]
    rms = np.sqrt(np.einsum("ij,ij->i", windows, windows) / 1024)
    rows, stats = _notes_for(
        np.arange(n) * HOP / SR,
        69 + 12 * np.log2(np.maximum(f, 1) / 440),
        c,
        rms,
        duration,
        0.65,
        check=lambda: progress(0.9),
    )
    progress(1.0)
    return _result([PitchNote(**row) for row in rows], stats, duration)
