"""Whisper.net.Runtime.Vulkan 1.9.6 native ABI. Execute exclusively in a child."""

import ctypes as c
import json
import os
import platform
import re
import subprocess
import sys
import zipfile
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

from .catalog import WHISPER_RUNTIME
from .models import verify_model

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


def native(package, root):
    # MS x64 passes aggregates over 8 bytes by address. Borrow the DLL-allocated
    # default structs (whisper.h v1.9.6); no handwritten layout beyond the prefixes.
    if sys.platform != "win32" or platform.machine().upper() != "AMD64":
        raise RuntimeError("Whisper requires the Windows x64 ABI")
    if not verify_model(package, WHISPER_RUNTIME):
        raise ValueError("Unexpected NuGet package")
    with zipfile.ZipFile(package) as z:
        for item in z.namelist():
            if item.startswith("build/win-x64/") and item.endswith(".dll"):
                z.extract(item, root)
    folder = root / "build/win-x64"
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


def _recognize(dll, ctx, path):
    x, sr = sf.read(path, dtype="float32", always_2d=True)
    pcm = np.ascontiguousarray(resample_poly(x.mean(1), 16000, sr), np.float32)
    wp = dll.whisper_full_default_params_by_ref(0)
    if not wp:
        raise RuntimeError("Whisper 参数初始化失败")
    try:
        opts = ParamsHead.from_address(wp)
        opts.threads = 8
        opts.no_context = True
        opts.progress = opts.timestamps = opts.realtime = False
        if dll.whisper_full(ctx, wp, pcm.ctypes.data, len(pcm)):
            raise RuntimeError("Whisper 推理失败")
        return [
            (
                dll.whisper_full_get_segment_t0(ctx, i),
                dll.whisper_full_get_segment_text(ctx, i).decode("utf8", "replace"),
            )
            for i in range(dll.whisper_full_n_segments(ctx))
        ]
    finally:
        dll.whisper_free_params(wp)


def _self_test(dll, ctx, folder):
    # All synthesis stays local in Windows SAPI, no audio fixture or network needed.
    path = folder / "check.wav"
    command = """
        $ErrorActionPreference='Stop'
        Add-Type -AssemblyName System.Speech
        $s=New-Object System.Speech.Synthesis.SpeechSynthesizer
        try {
            $s.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::NotSet,
                [System.Speech.Synthesis.VoiceAge]::NotSet,0,
                [System.Globalization.CultureInfo]::GetCultureInfo('en-US'))
            $s.SetOutputToWaveFile($env:SONGFORGE_CHECK_WAVE)
            $s.Speak('The quick brown fox jumps over the lazy dog.')
        } finally { $s.Dispose() }
    """
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
        env={**os.environ, "SONGFORGE_CHECK_WAVE": str(path)},
        check=True,
        stdout=subprocess.DEVNULL,
        timeout=20,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    text = " ".join(t for _, t in _recognize(dll, ctx, path))
    words = re.findall("[a-z]+", text.lower())
    if len(set(words) & {"quick", "brown", "fox", "jumps", "over", "lazy", "dog"}) < 5:
        raise RuntimeError("Whisper GPU 自检失败")


def run(model, package, vocals, folder, mode):
    root = Path(folder)
    dll = native(Path(package), root)
    cp = dll.whisper_context_default_params_by_ref()
    if not cp:
        raise RuntimeError("Whisper 初始化失败")
    try:
        params = ContextHead.from_address(cp)
        params.gpu = mode == "vulkan"
        params.device = 0
        params.flash = False
        ctx = dll.whisper_init_from_file_with_params(model.encode(), cp)
    finally:
        dll.whisper_free_context_params(cp)
    if not ctx:
        raise RuntimeError("Whisper 模型加载失败")
    try:
        if mode == "vulkan":
            _self_test(dll, ctx, root)
        segments = _recognize(dll, ctx, vocals)
        (root / "segments.json").write_text(
            json.dumps(segments, ensure_ascii=False), encoding="utf8"
        )
    finally:
        dll.whisper_free(ctx)


def main(argv: Sequence[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 5 or args[-1] not in {"vulkan", "cpu"}:
        raise ValueError("Whisper 子进程参数无效")
    run(*args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
