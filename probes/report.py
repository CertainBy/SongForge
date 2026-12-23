"""Assemble local measurements, excluding audio and lyrics. Run from the repo root on Windows."""

import importlib.metadata
import json
import subprocess
import sys
import time
from dataclasses import asdict
from pathlib import Path

from measure import BASE, OUT, checked, source
from quality import read
from songforge.adapters.ffmpeg import discover_tools, probe_audio
from songforge.adapters.gpu import enumerate_devices


def size(folder):
    return sum(
        f.stat().st_size for f in folder.rglob("*") if f.is_file() and "__pycache__" not in f.parts
    )


def ffmpeg_footprint(tools):
    # Hold the two processes waiting for input until their loaded modules have been listed.
    paths = set()
    for exe in (tools.ffmpeg, tools.ffprobe):
        with subprocess.Popen(
            [exe, "-v", "error", "-i", "pipe:0"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ) as p:
            try:
                time.sleep(0.4)
                command = (
                    f"(Get-Process -Id {p.pid}).Modules | "
                    "ForEach-Object {$_.FileName} | ConvertTo-Json"
                )
                names = json.loads(
                    subprocess.check_output(
                        ["powershell.exe", "-NoProfile", "-Command", command],
                        creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                )
                paths.update(Path(n) for n in names if Path(n).parent == exe.parent)
            finally:
                p.communicate(b"")
    if not {tools.ffmpeg, tools.ffprobe} <= paths:
        raise RuntimeError("FFmpeg inventory incomplete")
    return sum(p.stat().st_size for p in paths), [p.name for p in sorted(paths)]


def main():
    tools = discover_tools()
    ffsize, files = ffmpeg_footprint(tools)
    specs = json.loads((BASE / "weights.json").read_text())
    weights = {s["model_id"]: checked(s["filename"]).stat().st_size for s in specs}
    rt = {
        "cpython": size(Path(sys.base_prefix)),
        "venv_including_dev": size(Path(sys.prefix)),
        "native_whisper": size(OUT / "vk"),
        "ffmpeg_loaded": ffsize,
    }
    data = {
        "runtime_bytes": rt,
        "runtime_total": sum(rt.values()),
        "ffmpeg_modules": files,
        "model_bytes": weights,
        "models_total": sum(weights.values()),
        "packages": {
            p: importlib.metadata.version(p)
            for p in (
                "PySide6",
                "httpx",
                "mutagen",
                "numpy",
                "scipy",
                "soundfile",
                "onnxruntime-directml",
                "pytest",
                "ruff",
            )
        },
        "devices": {
            kind: [asdict(d) for d in enumerate_devices(kind)]
            for kind in ("dxgi", "directml", "vulkan")
        },
        "tracks": [],
    }
    for i in (0, 1):
        audio = asdict(probe_audio(source(i)))
        del audio["path"], audio["metadata"]
        keys = [
            f"{model}{i}-{backend}"
            for model, backend in [("mdx", "directml"), ("mel", "directml"), ("mel", "cpu")]
        ]
        keys += [
            f"asr{i}-{option}"
            for option in ("cpu", "vulkan", "vulkan-noflash", "vulkan-nocoop", "vulkan-safe")
        ]
        keys += [f"{name}{i}" for name in ("swift", "crepe", "yin", "quality", "lyrics")]
        track = {"audio": audio}
        for key in keys:
            track[key] = read(key)
        data["tracks"].append(track)
    output = OUT / "phase1.json"
    output.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    print(output, rt, data["runtime_total"], weights, data["models_total"])


if __name__ == "__main__":
    main()
