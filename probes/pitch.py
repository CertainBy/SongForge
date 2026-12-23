"""ONNX F0 sweeps on local Mel-Band RoFormer vocals, without the Python model packages."""

import json
import sys

import numpy as np
import onnxruntime as ort
import soundfile as sf
from scipy.signal import resample_poly

from measure import OUT, Measure, checked

SR = 16000


def estimate(key, x):
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 4
    session = ort.InferenceSession(
        str(checked("swift.onnx" if key == "swift" else "crepe-tiny.onnx")),
        opts,
        providers=["CPUExecutionProvider"],
    )
    if key == "swift":
        freq, conf = session.run(
            None,
            {
                "audio": x[None, :],
                "fmin": np.asarray(65, np.float32),
                "fmax": np.asarray(1100, np.float32),
            },
        )
        freq, conf = freq[0], conf[0]
        hop = 256
        conf[np.abs(x[: len(freq) * hop].reshape(-1, hop)).max(1) < 0.001] = 0
    else:
        hop = 160
        frames = np.lib.stride_tricks.sliding_window_view(np.pad(x, 512), 1024)[::hop]
        sal = np.concatenate(
            [
                session.run(None, {"frames": np.ascontiguousarray(frames[i : i + 256])})[0]
                for i in range(0, len(frames), 256)
            ]
        )
        local = np.clip(sal.argmax(1)[:, None] + np.arange(-4, 5), 0, 359)
        w = np.take_along_axis(sal, local, axis=1)
        cents = 1997.3794084376191 + 20 * (local * w).sum(1) / np.maximum(w.sum(1), 1e-10)
        freq = 10 * 2 ** (cents / 1200)
        conf = sal.max(1)
    time = np.arange(len(freq)) * hop / SR
    frames = np.lib.stride_tricks.sliding_window_view(np.pad(x, 512), 1024)[::hop][: len(freq)]
    rms = np.sqrt((frames**2).mean(1))
    return time, 69 + 12 * np.log2(np.maximum(freq, 1) / 440), conf, rms


def notes_for(time, midi, conf, rms, duration, minimum, span=0.10):
    # Group stable runs relative to a moving median to tolerate natural vibrato.
    dt = time[1]
    active = rms >= 0.012
    ok = active & (conf >= minimum) & (midi >= 36) & (midi <= 84) & np.isfinite(midi)
    rows = []
    used = np.zeros(len(ok), bool)
    start = None
    for i in range(len(ok) + 1):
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


def run(track, key):
    with Measure(f"{key}{track}") as metrics:
        stereo, sr = sf.read(OUT / f"mel{track}-directml-vox.flac", dtype="float32")
        duration = len(stereo) / sr
        x = resample_poly(stereo.mean(1), SR, sr).astype(np.float32)
        x.tofile(OUT / f"vox{track}.raw")
        arrays = estimate(key, x)
        entries = [0.5, 0.65, 0.8] if key == "swift" else [0.4, 0.58, 0.7]
        notes, result = notes_for(*arrays, duration, entries[1])
        text = json.dumps(notes, separators=(",", ":"), allow_nan=False)
        (OUT / f"{key}{track}.reference.json").write_bytes(text.encode())
    np.savez(
        OUT / f"{key}{track}.npz", **dict(zip(("time", "midi", "conf", "rms"), arrays, strict=True))
    )
    sweep = [notes_for(*arrays, duration, threshold)[1] for threshold in entries]
    metrics.report(
        duration,
        device="CPU",
        bytes=len(text),
        input_delta=len(x) / SR - duration,
        frame_step=arrays[0][1],
        **result,
        sweep=sweep,
    )


if __name__ == "__main__":
    run(int(sys.argv[1]), sys.argv[2])
