"""Aggregate local diagnostics. No lyrics, source paths or audio included in the report."""

import json
import re

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

from measure import OUT
from songforge.adapters.ffmpeg import transcode_audio


def read(stem):
    return json.loads((OUT / (stem + ".json")).read_text(encoding="utf8"))


def words(segments):
    tokens = []
    for s in segments:
        for index, t in enumerate(re.findall("[a-z0-9]+", re.sub("['’]", "", s["text"].lower()))):
            tokens.append((t, s["start"], index))
    return tokens


def lyrics(i):
    lines = []
    for line in (OUT / f"lyrics{i}.lrc").read_text(encoding="utf8").splitlines():
        m = re.match(r"\[(\d+):([\d.]+)\](.*)", line)
        if m:
            lines.append({"start": int(m[1]) * 60 + float(m[2]), "text": m[3]})
    return words(lines)


def asr(i, key):
    # Minimum edit path over the whole lyric, not isolated matches to repeated choruses.
    a = lyrics(i)
    b = words(read(key + ".segments"))
    dist = [list(range(len(b) + 1))]
    for k, x in enumerate(a, 1):
        row = [k]
        prev = dist[-1]
        for j, y in enumerate(b, 1):
            row.append(min(prev[j] + 1, row[-1] + 1, prev[j - 1] + int(x[0] != y[0])))
        dist.append(row)
    k, j = len(a), len(b)
    aligned = []
    while k or j:
        if k and j and dist[k][j] == dist[k - 1][j - 1] + (a[k - 1][0] != b[j - 1][0]):
            if a[k - 1][0] == b[j - 1][0]:
                aligned.append((a[k - 1], b[j - 1]))
            k -= 1
            j -= 1
        elif k and dist[k][j] == dist[k - 1][j] + 1:
            k -= 1
        else:
            j -= 1
    offsets = [y[1] - x[1] for x, y in aligned if x[2] == y[2] == 0]
    result = dict(
        ref_words=len(a),
        words=len(b),
        edits=dist[-1][-1],
        wer=dist[-1][-1] / len(a),
        anchors=len(offsets),
        offset_s=float(np.median(offsets)) if offsets else None,
        abs_offset_s=float(np.median(np.abs(offsets))) if offsets else None,
    )
    if i == 1:
        result.update(
            verse_ref=sum(17.43 <= x[1] < 52.88 for x in a),
            verse_matched=sum(17.43 <= x[1] < 52.88 for x, _ in aligned),
        )
    return result


def f0(i):
    a, b = [np.load(OUT / f"{name}{i}.npz") for name in ("swift", "crepe")]
    t = a["time"]
    j = np.minimum(np.round(t / 0.01).astype(int), len(b["time"]) - 1)
    voiced = (a["rms"] >= 0.012) & (a["conf"] >= 0.65) & (b["conf"][j] >= 0.58)
    diff = np.abs(a["midi"] - b["midi"][j])
    result = {}
    intervals = [("full", 0, 900)]
    if i == 1:
        intervals += [("verse", 17.43, 52.88), ("chorus", 54.25, 73.61)]
    for region, start, end in intervals:
        subset = voiced & (t >= start) & (t < end)
        dt = min(end, read(f"mel{i}-directml")["duration"]) - start
        stats = {
            "common_s": float(subset.sum() * 0.016),
            "within_50_cents": float((diff[subset] <= 0.5).mean()),
            "octave_disagreement": float((abs(diff[subset] - 12) <= 1).mean()),
        }
        for name in ("swift", "crepe"):
            notes = read(f"{name}{i}.reference")
            used = sum(max(0, min(end, n["end"]) - max(start, n["start"])) for n in notes)
            stats[name + "_coverage"] = used / dt
        result[region] = stats
    return result


def swift_review(i):
    """Provisional triage for the two rock fixtures. No ground-truth calibration implied."""
    m = read(f"swift{i}")
    minimums = {
        "voiced_seconds": min(8.0, max(2.0, m["duration"] * 0.10)),
        "coverage": 0.25,
        "active_coverage": 0.35,
        "stability": 0.60,
        "confidence": 0.84,
    }
    reasons = [k for k, low in minimums.items() if m[k] < low]
    jumps = m["octave"] / max(1, m["neighbors"])
    if m["neighbors"] >= 30 and jumps > 0.03:
        reasons.append("octave_jumps")
    return dict(minimums=minimums, octave_ratio=jumps, review_reasons=reasons)


def signal_stats(i, key):
    info = read(key)
    v, rate = sf.read(OUT / (key + "-vox.flac"), dtype="float32")
    b, _ = sf.read(OUT / (key + "-inst.flac"), dtype="float32")
    v /= info["files"]["vox"]["gain"]
    b /= info["files"]["inst"]["gain"]
    side = (v[:, 0] - v[:, 1]) / 2

    def db(ratio):
        return float(10 * np.log10(max(ratio, 1e-12)))

    stats = {
        "voice_side_fraction_db": db(np.mean(side**2) / np.mean(v**2)),
        "voice_backing_cosine": float(np.mean(v * b) / np.sqrt(np.mean(v * v) * np.mean(b * b))),
    }
    # Same time-frequency bins for both models. This is a proxy, not stem SDR.
    pitch = read(f"swift{i}.reference")
    center = np.asarray([int(16000 * (n["start"] + n["end"]) / 2) for n in pitch])
    f0 = 440 * 2 ** ((np.asarray([n["midi"] for n in pitch]) - 69) / 12)
    bins = np.round(f0[:, None] * np.arange(1, 6) * 2048 / 16000).astype(int)
    bins = np.clip(bins[:, :, None] + np.arange(-1, 2), 0, 1024)

    def energy(stereo):
        mono = resample_poly(stereo.mean(1), 16000, rate)
        windows = np.lib.stride_tricks.sliding_window_view(np.pad(mono, 1024), 2048)[center]
        energy = abs(np.fft.rfft(windows * np.hanning(2048))) ** 2
        return energy[np.arange(len(center))[:, None, None], bins].sum((1, 2))

    stats["median_harmonic_vocal_backing_db"] = float(
        np.median(10 * np.log10((energy(v) + 1e-9) / (energy(b) + 1e-9)))
    )
    mp3 = OUT / (key + "-inst.mp3")
    if mp3.exists():
        mp3.unlink()
    encoded = transcode_audio(OUT / (key + "-inst.flac"), mp3, reference_duration=info["duration"])
    stats.update(mp3_bytes=encoded.size_bytes, mp3_delta=encoded.duration_sec - info["duration"])
    return stats


def main():
    for i in range(2):
        result = {"f0": f0(i), "swift_review": swift_review(i)}
        for name in ("cpu", "vulkan", "vulkan-noflash", "vulkan-nocoop", "vulkan-safe"):
            key = f"asr{i}-{name}"
            if (OUT / f"{key}.segments.json").exists():
                result[name] = asr(i, key)
        for model in ("mdx", "mel"):
            result[model] = signal_stats(i, f"{model}{i}-directml")
        (OUT / f"quality{i}.json").write_text(json.dumps(result, indent=2))
        print(i, result)


if __name__ == "__main__":
    main()
