"""Pinned, model-specific acquisition. No runtime dependencies on development assets."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

from songforge.adapters.models import ModelError, ModelSpec, acquire_model, verify_model
from songforge.domain.models import ModelId, SeparationProfile
from songforge.domain.protocol import ModelStatusItem, WorkerSettings


def _hub(repo: str, filename: str) -> tuple[str, ...]:
    return tuple(
        f"https://{host}/{repo}/resolve/main/{filename}"
        for host in ("hf-mirror.com", "huggingface.co")
    )


MEL = ModelSpec(
    ModelId.MEL,
    "1",
    "vocals",
    "mel-roformer.fp16.onnx",
    "adcbbb826f12453fbb86652b503242d565a9c81cdef1bca2fe0e54752eba91ef",
    464050097,
    _hub("phuongnse/mel-roformer-kim-onnx", "mel-roformer.fp16.onnx"),
    "MIT",
)
MDX = ModelSpec(
    ModelId.MDX,
    "1",
    "vocals",
    "mdx.onnx",
    "534b2070fcc7df514b13ef660dc8cbb328679c2374d04354a5c42bb14ecce111",
    66762490,
    _hub("LeeAeron/uvr_mdx-net", "UVR-MDX-NET-Voc_FT.onnx"),
    "Mirror: MIT. Upstream weights grant unconfirmed (Anjok07, aufr33).",
)
SWIFT = ModelSpec(
    ModelId.SWIFT,
    "0.3.0",
    "pitch",
    "swift.onnx",
    "6385e8c2ebc3872e82c9ff5946228de44cd3be77a750ea53698b7dbfe94b0a22",
    135090,
    (
        "https://raw.githubusercontent.com/lars76/swift-f0/v0.3.0/swift_f0/model.onnx",
        "https://cdn.jsdelivr.net/gh/lars76/swift-f0@v0.3.0/swift_f0/model.onnx",
    ),
    "MIT",
)
WHISPER = ModelSpec(
    ModelId.WHISPER,
    "1",
    "asr",
    "ggml-small.en-q5_1.bin",
    "bfdff4894dcb76bbf647d56263ea2a96645423f1669176f4844a1bf8e478ad30",
    190098681,
    _hub("ggerganov/whisper.cpp", "ggml-small.en-q5_1.bin"),
    "MIT",
)
WHISPER_RUNTIME = ModelSpec(
    ModelId.WHISPER_RUNTIME,
    "1.9.6",
    "runtime",
    "vk.zip",
    "d2fcb589269d1a70ae164f1402adba977aad3504579dfb50fe993674527be11e",
    38798245,
    (
        "https://api.nuget.org/v3-flatcontainer/whisper.net.runtime.vulkan/1.9.6/"
        "whisper.net.runtime.vulkan.1.9.6.nupkg",
        "https://www.nuget.org/api/v2/package/Whisper.net.Runtime.Vulkan/1.9.6",
    ),
    "MIT",
)
CATALOG = {m.model_id: m for m in (MEL, MDX, SWIFT, WHISPER, WHISPER_RUNTIME)}


def separation_spec(profile: SeparationProfile) -> ModelSpec:
    return CATALOG[profile.model_id]


def _candidate(directory: Path, spec: ModelSpec) -> Path | None:
    for name in dict.fromkeys([spec.filename, spec.urls[0].split("/")[-1]]):
        for p in (directory / name, directory / spec.model_id / spec.version / name):
            if p.is_file():
                return p
    return None


def offline_candidate(spec: ModelSpec) -> Path | None:
    for directory in os.environ.get("SONGFORGE_OFFLINE_MODELS_DIR", "").split(os.pathsep):
        if directory and (p := _candidate(Path(directory), spec)):
            return p
    return None


def status(root: Path) -> tuple[ModelStatusItem, ...]:
    items = []
    for spec in CATALOG.values():
        p = root / spec.model_id / spec.version / spec.filename
        if not p.is_file():
            p = _candidate(root, spec) or offline_candidate(spec) or p
        try:
            present = p.is_file()
            ok = verify_model(p, spec)
            items.append(
                ModelStatusItem(
                    spec.model_id,
                    spec.role,
                    present,
                    ok,
                    spec.size_bytes,
                    str(p) if present else "",
                    "校验通过" if ok else "校验失败" if present else "按需获取",
                )
            )
        except OSError:
            items.append(
                ModelStatusItem(
                    spec.model_id,
                    spec.role,
                    False,
                    False,
                    spec.size_bytes,
                    message_zh="文件不可读取",
                )
            )
    return tuple(items)


def ensure(
    root: Path,
    spec: ModelSpec,
    settings: WorkerSettings,
    *,
    source="auto",
    local_path: str | None = None,
    proxy_url: str | None = None,
    progress=None,
) -> Path:
    if source not in {"auto", "mirror", "proxy", "local"}:
        raise ModelError("无效下载源")
    local = None
    if source == "local":
        if not local_path:
            raise ModelError("请选择离线文件或目录")
        path = Path(local_path)
        local = _candidate(path, spec) if path.is_dir() else path
        if not local:
            raise ModelError("目录中没有匹配文件")
    elif source == "auto":
        local = _candidate(root, spec) or offline_candidate(spec)
        # Let acquire_model repair a corrupt managed copy from an external source.
        if local == root / spec.model_id / spec.version / spec.filename:
            local = offline_candidate(spec)
    urls = spec.urls
    if urls[0].startswith("https://hf-mirror.com/"):
        mirror = settings.model_mirror_url.strip().rstrip("/")
        urls = (
            tuple([mirror + urls[0][len("https://hf-mirror.com") :]] if mirror else []) + urls[1:]
        )
    if source == "mirror":
        urls = urls[:1]
    proxy = (proxy_url or settings.proxy_url or None) if source in {"auto", "proxy"} else None
    if source == "proxy" and not proxy:
        raise ModelError("请先配置下载代理")
    return acquire_model(
        replace(spec, urls=urls), root, offline=local, proxy=proxy, progress=progress
    )
