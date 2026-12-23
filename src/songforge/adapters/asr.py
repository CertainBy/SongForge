"""Local transcription with backend verification, bounded native process and CPU fallback."""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from songforge.adapters import gpu
from songforge.domain.models import ReviewFlag
from songforge.domain.protocol import WorkerSettings
from songforge.domain.shengyu import validate_lrc_content

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Transcription:
    lyrics: str
    device: gpu.Device
    flags: tuple[ReviewFlag, ...] = (ReviewFlag.ASR_LYRICS_UNVERIFIED,)


def _lrc(segments, duration):
    lines = []
    for timestamp, text in segments:
        text = " ".join(re.sub(r"\[[^\]]*\]", "", text).split())
        if text and 0 <= timestamp <= duration * 100:
            minute, rest = divmod(timestamp, 6000)
            lines.append(f"[{minute:02}:{rest // 100:02}.{rest % 100:02}]{text}")
    result = "\n".join(lines)
    if validate_lrc_content(result, duration):
        raise ValueError("未识别出有效同步歌词")
    return result


def _transcribe(vocals, model, runtime, device, work, check, duration):
    env = {
        **os.environ,
        "GGML_VK_DISABLE_COOPMAT": "1",
        "GGML_VK_DISABLE_F16": "1",
        "GGML_VK_DISABLE_FUSION": "1",
        "PYTHONUTF8": "1",
    }
    if device.backend == "vulkan":
        env["GGML_VK_VISIBLE_DEVICES"] = str(device.index)
    with tempfile.TemporaryDirectory(dir=work, prefix="asr-") as tmp:
        entry = (
            ["--whisper-child"]
            if getattr(sys, "frozen", False)
            else ["-m", "songforge.adapters._whisper_child"]
        )
        cmd = [
            sys.executable,
            *entry,
            str(model),
            str(runtime),
            str(vocals),
            tmp,
            device.backend,
        ]
        deadline = time.monotonic() + max(120, duration * 5)
        with subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as p:
            try:
                while True:
                    check()
                    if time.monotonic() > deadline:
                        raise TimeoutError("Whisper 运行超时")
                    try:
                        _, logs = p.communicate(timeout=0.2)
                        break
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if p.poll() is None:
                    p.kill()
                    p.communicate()
        trace = logs.decode("utf8", "replace")
        if p.returncode:
            log.warning("Whisper %s child exit %s: %s", device.backend, p.returncode, trace[-260:])
            raise RuntimeError("Whisper 初始化、短句自检或推理失败")
        if device.backend == "vulkan":
            if (
                not re.search(
                    r"ggml_vulkan:\s*0\s*=\s*" + re.escape(device.name) + r"\s*\(", trace, re.I
                )
                or "using Vulkan0 backend" not in trace
            ):
                raise RuntimeError("Whisper GPU 设备名或后端核对失败")
        segments = json.loads((Path(tmp) / "segments.json").read_text(encoding="utf8"))
        return Transcription(_lrc(segments, duration), device)


def transcribe(
    vocals: Path,
    model: Path,
    runtime: Path,
    settings: WorkerSettings,
    *,
    work: Path,
    duration: float,
    check=lambda: None,
) -> Transcription:
    check()
    device = gpu.select_device(
        "vulkan", preferred=settings.preferred_gpu, force_cpu=settings.force_cpu
    )
    try:
        return _transcribe(vocals, model, runtime, device, work, check, duration)
    except (RuntimeError, OSError, ValueError):
        if device.backend == "cpu":
            raise
        log.warning("Whisper Vulkan 无法通过校验，回退 CPU", exc_info=True)
        check()
        return _transcribe(vocals, model, runtime, gpu.select_device("cpu"), work, check, duration)
