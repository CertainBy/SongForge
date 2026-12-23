"""Fetch a pinned model from an offline file or ordered HTTPS sources.

The worker serializes acquisitions for a destination. Pin the manifest in the application,
never accept an expected digest from the same untrusted offline media as the weights.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from urllib.parse import urlsplit

import httpx


class ModelError(RuntimeError):
    """A valid model could not be obtained; an existing installed file was not changed."""


@dataclass(frozen=True, slots=True)
class ModelSpec:
    model_id: str
    version: str
    role: str
    filename: str
    sha256: str
    size_bytes: int
    urls: tuple[str, ...]
    license: str

    def __post_init__(self):
        object.__setattr__(self, "urls", tuple(self.urls))
        for token in (self.model_id, self.version, self.filename):
            if (
                not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,180}", token)
                or token.endswith(".")
                or PureWindowsPath(token).is_reserved()
            ):
                raise ValueError("模型清单包含无效路径")
        if not re.fullmatch("[a-f0-9]{64}", self.sha256) or (
            type(self.size_bytes) is not int or self.size_bytes <= 0
        ):
            raise ValueError("模型清单缺少有效的大小或 SHA-256")
        for url in self.urls:
            parts = urlsplit(url)
            if parts.scheme != "https" or not parts.hostname or parts.username is not None:
                raise ValueError("模型下载源必须是 HTTPS 地址")


def verify_model(path: Path, spec: ModelSpec) -> bool:
    if not path.is_file() or path.stat().st_size != spec.size_bytes:
        return False
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() == spec.sha256


def _transfer(client, url, spec, part, progress):
    start = part.stat().st_size if part.is_file() else 0
    headers = {"Accept-Encoding": "identity"}
    if start:
        headers["Range"] = f"bytes={start}-"
    with client.stream("GET", url, headers=headers, follow_redirects=True) as response:
        if response.url.scheme != "https":
            raise ModelError("下载被重定向至非 HTTPS 地址")
        if response.status_code == 416 and start:
            part.unlink()
            raise ModelError("断点已失效，请重试")
        response.raise_for_status()
        if response.status_code == 206:
            expected = f"bytes {start}-{spec.size_bytes - 1}/{spec.size_bytes}"
            if response.headers.get("content-range") != expected:
                raise ModelError("服务器返回错误的断点区间")
        elif response.status_code == 200:
            start = 0  # A server ignoring Range sent the complete file.
        else:
            raise ModelError("服务器返回意外状态")
        done = start
        with part.open("ab" if start else "wb") as file:
            for block in response.iter_bytes(chunk_size=256 * 1024):
                if done + len(block) > spec.size_bytes:
                    raise ModelError("文件大于清单声明的大小")
                file.write(block)
                done += len(block)
                if progress:
                    progress(done, spec.size_bytes)


def acquire_model(
    spec: ModelSpec,
    root: Path,
    *,
    offline: Path | None = None,
    proxy: str | None = None,
    client: httpx.Client | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> Path:
    """Reuse a verified cache or atomically install. Explicit offline never uses the network."""
    root = Path(root).resolve()
    folder = root / spec.model_id / spec.version
    if not folder.resolve().is_relative_to(root):
        raise ModelError("模型目录超出指定路径")
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / spec.filename
    part = folder / f".{spec.sha256}.part"
    if target.is_symlink() or part.is_symlink():
        raise ModelError("拒绝写入符号链接")
    if verify_model(target, spec):
        return target
    if offline is not None:
        path = Path(offline)
        if not path.is_file() or path.stat().st_size != spec.size_bytes:
            raise ModelError("离线模型文件缺失或大小不符")
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            staged = Path(tmp) / "import"
            with path.open("rb") as src, staged.open("xb") as dst:
                while block := src.read(1024 * 1024):
                    if dst.tell() + len(block) > spec.size_bytes:
                        raise ModelError("离线模型大小发生变化")
                    dst.write(block)
                    if progress:
                        progress(dst.tell(), spec.size_bytes)
            if not verify_model(staged, spec):
                raise ModelError("离线模型 SHA-256 校验失败")
            os.replace(staged, target)
        return target
    if client is None:
        with httpx.Client(
            proxy=proxy, trust_env=False, timeout=httpx.Timeout(50, connect=10)
        ) as owned:
            return acquire_model(spec, root, client=owned, progress=progress)
    if proxy:
        raise ValueError("自定义客户端应自行设置代理")
    if part.exists() and part.stat().st_size >= spec.size_bytes:
        if verify_model(part, spec):
            os.replace(part, target)
            return target
        part.unlink()
    failures = []
    for url in spec.urls:
        for attempt in range(2):
            resumed = part.is_file() and part.stat().st_size > 0
            try:
                _transfer(client, url, spec, part, progress)
            except httpx.HTTPError as exc:
                failures.append(type(exc).__name__)
                break
            except ModelError as exc:
                failures.append(str(exc))
                part.unlink(missing_ok=True)
            else:
                if verify_model(part, spec):
                    os.replace(part, target)
                    return target
                if part.stat().st_size < spec.size_bytes:
                    failures.append("下载不完整，保留断点")
                    break
                failures.append("SHA-256 校验失败")
                part.unlink()
            if not resumed or attempt:
                break
    raise ModelError("无法获取模型，请检查代理、镜像或导入离线文件：" + ", ".join(failures))
