"""One isolated process per song, pinned Windows x64 Whisper.net.Runtime.Vulkan native build."""

import ctypes as c
import hashlib
import json
import os
import platform
import sys
import zipfile

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

from measure import OUT, Measure, checked
from songforge.adapters.gpu import select_device

P, INT, S = c.c_void_p, c.c_int, c.c_char_p


class ContextHead(c.Structure):
    _fields_ = [("gpu", c.c_bool), ("flash", c.c_bool), ("device", INT)]


class ParamsHead(c.Structure):
    _fields_ = [
        ("strategy", INT),
        ("threads", INT),
        ("ctx", INT),
        ("offset", INT),
        ("duration", INT),
        ("translate", c.c_bool),
        ("no_context", c.c_bool),
        ("no_timestamps", c.c_bool),
        ("single_segment", c.c_bool),
        ("special", c.c_bool),
        ("progress", c.c_bool),
        ("realtime", c.c_bool),
        ("timestamps", c.c_bool),
    ]


def native():
    # MS x64 passes aggregates over 8 bytes by address. Borrow the DLL-allocated
    # default structs (whisper.h v1.9.6); no handwritten layout beyond the prefixes.
    if sys.platform != "win32" or platform.machine().upper() != "AMD64":
        raise RuntimeError("This probe requires the Windows x64 ABI")
    package = OUT / "vk.zip"
    if (
        hashlib.sha256(package.read_bytes()).hexdigest()
        != "d2fcb589269d1a70ae164f1402adba977aad3504579dfb50fe993674527be11e"
    ):
        raise ValueError("Unexpected NuGet package")
    with zipfile.ZipFile(package) as z:
        for item in z.namelist():
            if item.startswith("build/win-x64/") and item.endswith(".dll"):
                z.extract(item, OUT / "vk")
    folder = OUT / "vk/build/win-x64"
    with os.add_dll_directory(str(folder)):
        dll = c.CDLL(str(folder / "whisper.dll"))
    specs = {
        "version": (S, []),
        "context_default_params_by_ref": (P, []),
        "init_from_file_with_params": (P, [S, P]),
        "full_default_params_by_ref": (P, [INT]),
        "full": (INT, [P, P, P, INT]),
        "full_n_segments": (INT, [P]),
        "full_get_segment_text": (S, [P, INT]),
        "full_get_segment_t0": (c.c_int64, [P, INT]),
        "full_get_segment_t1": (c.c_int64, [P, INT]),
        "free": (None, [P]),
        "free_context_params": (None, [P]),
        "free_params": (None, [P]),
    }
    for name, (ret, args) in specs.items():
        f = getattr(dll, "whisper_" + name)
        f.restype = ret
        f.argtypes = args
    if not dll.whisper_version().startswith(b"1.9.6"):
        raise RuntimeError("Unsupported version")
    return dll


def run(track, backend, mode="default"):
    model = checked("ggml-small.en-q5_1.bin")
    card = select_device(backend)
    if card.backend != backend:
        raise RuntimeError(card)
    gpu = backend == "vulkan"
    if gpu:
        os.environ["GGML_VK_VISIBLE_DEVICES"] = str(card.index)
    key = f"asr{track}-{backend}" + ("-" + mode if mode != "default" else "")
    if mode in ("nocoop", "safe"):
        os.environ["GGML_VK_DISABLE_COOPMAT"] = "1"
    if mode == "safe":
        os.environ["GGML_VK_DISABLE_F16"] = "1"
        os.environ["GGML_VK_DISABLE_FUSION"] = "1"
    dll = native()
    with Measure(key) as metrics:
        x, sr = sf.read(OUT / f"mel{track}-directml-vox.flac", dtype="float32")
        pcm = np.ascontiguousarray(resample_poly(x.mean(1), 16000, sr), np.float32)
        cp = dll.whisper_context_default_params_by_ref()
        params = ContextHead.from_address(cp)
        params.gpu = gpu
        if mode in ("noflash", "safe"):
            params.flash = False
        params.device = 0
        ctx = dll.whisper_init_from_file_with_params(str(model).encode(), cp)
        if not ctx:
            raise RuntimeError("whisper init failed")
        wp = dll.whisper_full_default_params_by_ref(0)
        try:
            opts = ParamsHead.from_address(wp)
            opts.threads = 8
            opts.progress = opts.timestamps = opts.realtime = False
            if dll.whisper_full(ctx, wp, pcm.ctypes.data, len(pcm)):
                raise RuntimeError("whisper inference failed")
            segments = [
                dict(
                    start=dll.whisper_full_get_segment_t0(ctx, i) * 0.01,
                    end=dll.whisper_full_get_segment_t1(ctx, i) * 0.01,
                    text=dll.whisper_full_get_segment_text(ctx, i)
                    .decode("utf-8", "replace")
                    .strip(),
                )
                for i in range(dll.whisper_full_n_segments(ctx))
            ]
        finally:
            dll.whisper_free_params(wp)
            dll.whisper_free_context_params(cp)
            dll.whisper_free(ctx)
        if not segments:
            raise RuntimeError("No segments")
        path = OUT / f"{key}.segments.json"
        path.write_text(json.dumps(segments, ensure_ascii=False), encoding="utf-8")
    if gpu and not max(metrics.gpu.values(), default=0):
        raise RuntimeError("GPU execution unverified; check stderr")
    metrics.report(
        len(x) / sr,
        device=card.name,
        index=card.index,
        segments=len(segments),
        words=sum(len(s["text"].split()) for s in segments),
        bytes=path.stat().st_size,
        input_delta=len(pcm) / 16000 - len(x) / sr,
        first=segments[0]["start"],
        last=segments[-1]["end"],
    )


if __name__ == "__main__":
    run(int(sys.argv[1]), *sys.argv[2:])
