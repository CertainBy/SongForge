"""Full-track ONNX benchmarks. Spawn once per (track, model, device)."""

import argparse
import json
import time
from collections import Counter
from pathlib import Path

import numpy as np
import onnxruntime as ort
import soundfile as sf
from scipy import signal

from measure import OUT, Measure, checked, source
from songforge.adapters.gpu import select_device


def infer(session, block, mdx):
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


def separate(session, x, mdx):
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
    for j, i in enumerate(range(0, count + step, step)):
        sl = slice(i, i + width)
        out = infer(session, mix[:, sl], mdx)
        if not np.isfinite(out).all():
            raise ValueError("nonfinite prediction")
        acc[:, sl] += out * w
        weights[sl] += w
        if j == 0:
            profile = Path(session.end_profiling())
            entries = json.loads(profile.read_text())
            providers = Counter(
                e["args"]["provider"] for e in entries if e.get("args", {}).get("provider")
            )
            print("first window execution counts", providers, flush=True)
            profile.unlink()
        if j % 10 == 0:
            print("window", j, flush=True)
    return acc[:, step : step + count] / weights[step : step + count], providers


def stats(x):
    return {
        "rms_db": float(10 * np.log10(np.mean(x * x) + 1e-12)),
        "peak": float(abs(x).max()),
        "over_fullscale": float(np.mean(abs(x) >= 1.0)),
    }


def run(model, track, backend):
    mdx = model == "mdx"
    path = checked("mdx.onnx" if mdx else "mel-roformer.fp16.onnx")
    key = f"{model}{track}-{backend}"
    prefix = OUT / key
    card = select_device(backend)
    if card.backend != backend:
        raise RuntimeError(card)
    print(card, flush=True)
    with Measure(key) as metrics:
        opts = ort.SessionOptions()
        opts.enable_mem_pattern = False
        opts.intra_op_num_threads = 12
        opts.enable_profiling = True
        opts.profile_file_prefix = str(OUT / f"{key}-profile")
        opts.log_severity_level = 3
        session = ort.InferenceSession(str(path), opts, providers=card.ort_providers())
        session.disable_fallback()
        print(session.get_providers(), session.get_inputs()[0].shape, flush=True)
        load = time.perf_counter() - metrics.start
        mix, sr = sf.read(source(track), dtype="float32", always_2d=True)
        assert sr == 44100 and mix.shape[1] == 2
        mix = mix.T.copy()
        start = time.perf_counter()
        voice, counts = separate(session, mix, mdx)
        infer_time = time.perf_counter() - start
        if backend == "directml" and not counts.get("DmlExecutionProvider"):
            raise RuntimeError("DirectML was not executed")
        backing = mix - voice * (1.021 if mdx else 1)
        files = {}
        for suffix, audio in [("vox", voice), ("inst", backing)]:
            file = Path(f"{prefix}-{suffix}.flac")
            gain = 1 / max(1, float(abs(audio).max()) / 0.9999)
            sf.write(file, (audio * gain).T, sr, subtype="PCM_24")
            files[suffix] = dict(
                **stats(audio),
                gain=gain,
                size=file.stat().st_size,
                delta=(sf.info(file).frames - mix.shape[-1]) / sr,
            )
    metrics.report(
        mix.shape[1] / sr,
        device=card.name,
        index=card.index,
        load_s=load,
        first_window_providers=counts,
        inference_s=infer_time,
        files=files,
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("model", choices=["mel", "mdx"])
    cli.add_argument("track", type=int, choices=[0, 1])
    cli.add_argument("backend", choices=["directml", "cpu"])
    run(**vars(cli.parse_args()))
