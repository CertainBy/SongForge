"""Local support report. Only fixed fields and classified log events may leave the worker."""

from __future__ import annotations

import os
import platform
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from songforge import __version__
from songforge.adapters import catalog, ffmpeg, gpu
from songforge.domain.models import SongDraftStatus
from songforge.domain.workspace import is_link, managed_child
from songforge.storage.db import Database

# An exception, a native library or a multiline traceback can contain arbitrary
# filenames and plain (untimed) lyrics. Never copy a free-form log message.
_HEADER = re.compile(
    r"^(?:([0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}(?:[,.][0-9]{3})?) )?"
    r"(DEBUG|INFO|WARNING|ERROR|CRITICAL) +"
)
_EVENTS = {
    "Worker protocol_error",
    "Worker command_failed",
    "Worker processing_failed",
    "Worker worker_failed",
    "Worker 启动失败",
    "DirectML 分离失败，切换 CPU",
    "Whisper Vulkan 无法通过校验，回退 CPU",
    "Traceback (most recent call last):",
}
_ERROR_TYPES = {
    "AudioError",
    "ModelError",
    "ReleaseError",
    "ProtocolError",
    "ValueError",
    "TypeError",
    "RuntimeError",
    "OSError",
    "PermissionError",
    "FileNotFoundError",
    "TimeoutError",
    "sqlite3.OperationalError",
    "sqlite3.IntegrityError",
    "MemoryError",
}


def _redact(line: bytes) -> str:
    text = line.decode("utf8", "replace").strip()
    header = _HEADER.match(text)
    prefix = ""
    if header:
        prefix = header.group()
        text = text[header.end() :]
    if text in _EVENTS:
        return prefix + text
    if m := re.match(r"Whisper (vulkan|cpu) child exit (-?[0-9]{1,10}):", text):
        return prefix + m.group() + " [已脱敏]"
    error = text.partition(":")[0]
    if error in _ERROR_TYPES:
        return prefix + error + " [已脱敏]"
    if m := re.match(r'File ".+", line ([0-9]{1,6}), in ', text):
        return prefix + "调用位置 [已脱敏] L" + m[1]
    return prefix + "[已脱敏]"


def _recent_logs(path: Path, count: int = 200) -> list[str]:
    """Read backwards in blocks, bounding memory even for enormous native log lines."""
    if path.is_symlink() or not path.is_file():
        return []
    rows = []
    with path.open("rb") as log:
        pos = log.seek(0, os.SEEK_END)
        tail = b""
        first = True
        while pos and len(rows) < count:
            size = min(65536, pos)
            pos -= size
            log.seek(pos)
            parts = log.read(size).split(b"\n")
            parts[-1] += tail
            if first and len(parts) > 1 and not parts[-1]:
                parts.pop()
            first = False
            tail = parts[0][:512]
            for line in reversed(parts[1:]):
                rows.append(_redact(line[:512]))
                if len(rows) >= count:
                    break
        if len(rows) < count and (tail or rows):
            rows.append(_redact(tail))
    return rows[::-1]


def _version(path: Path) -> str:
    try:
        run = subprocess.run(
            [path, "-version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=5,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return "版本读取失败"
    match = re.match(rb"(?:ffmpeg|ffprobe) version ([A-Za-z0-9.+_~-]{1,80})(?:\s|$)", run.stdout)
    return match[1].decode("ascii") if match else "未知版本"


def _tools(root: Path) -> list[str]:
    try:
        tools = ffmpeg.discover_tools(root)
    except (ffmpeg.AudioError, OSError):
        return ["FFmpeg / ffprobe 未找到"]
    lines = []
    bundled = (root / "Runtime/ffmpeg/bin").resolve()
    for name, path in (("ffmpeg", tools.ffmpeg), ("ffprobe", tools.ffprobe)):
        # External tool locations can contain Windows account and media folder names.
        base = "<app_root>/Runtime/ffmpeg/bin" if path.parent == bundled else "<外部工具目录>"
        suffix = ".exe" if path.suffix.lower() == ".exe" else ""
        lines.append(f"{base}/{name}{suffix}  version {_version(path)}")
    return lines


def _gpu_info() -> list[str]:
    lines = []
    for backend, label in (("dxgi", "DXGI"), ("directml", "DirectML"), ("vulkan", "Vulkan")):
        try:
            devices = gpu.enumerate_devices(backend)
        except (OSError, RuntimeError, ValueError):
            lines.append(f"{label} 枚举失败")
            continue
        if not devices:
            lines.append(f"{label} 无可用设备")
        for card in devices:
            name = card.name if re.fullmatch(r"[\w .()®™+-]{1,128}", card.name) else "[已脱敏]"
            memory = f"  {card.dedicated_bytes // 2**20} MiB" if card.dedicated_bytes else ""
            lines.append(f"{label} [{card.index}] {name}{memory}")
    return lines


def _statistics(db: Database) -> list[str]:
    # Do not materialize song summaries: their IDs are derived from artist and title.
    counts = dict(db.conn.execute("SELECT draft_status,count(*) FROM songs GROUP BY draft_status"))
    lines = [f"{status.value}={counts.get(status.value, 0)}" for status in SongDraftStatus]
    rows = db.conn.execute(
        "SELECT batch_id, count(*), sum(size_bytes) FROM batches "
        "GROUP BY batch_id ORDER BY batch_id"
    ).fetchall()
    lines.append(f"批次总数={len(rows)}")
    for batch, songs, size in rows:
        label = batch if re.fullmatch(r"B[0-9]{4,}", batch) else "[已脱敏]"
        lines.append(f"{label}  {songs} 首  {int(size)} B")
    return lines


def export_diagnostics(db: Database) -> Path:
    ws = db.workspace
    if is_link(ws.logs_dir):
        raise ValueError("拒绝写入符号链接或目录联接")
    models = catalog.status(ws.models_dir)
    try:
        tail = _recent_logs(managed_child(ws.logs_dir, "worker.log"))
    except (OSError, ValueError):
        tail = ["日志读取失败"]
    now = datetime.now()
    lines = [
        f"SongForge {__version__}  {now:%Y-%m-%d %H:%M:%S}",
        f"OS {platform.system()} {platform.release()} {platform.version()} {platform.machine()}",
        f"Python {platform.python_version()}  frozen={bool(getattr(sys, 'frozen', False))}",
        "",
        "[GPU]",
        *_gpu_info(),
        "",
        "[FFmpeg]",
        *_tools(ws.root),
        "",
        "[模型]",
        *(
            f"{item.model_id}  installed={item.installed}  SHA-256={item.verified_sha256}"
            for item in models
        ),
        "",
        "[SQLite]",
        *_statistics(db),
        "",
        "[worker.log 最近 200 行，已脱敏]",
        *(tail or ["暂无记录"]),
    ]
    base = f"diagnostics-{now:%Y%m%d-%H%M%S}"
    # Exclusive creation also protects an existing report or symlink at the target name.
    for i in range(1000):
        path = managed_child(ws.logs_dir, base + (f"-{i}" if i else "") + ".txt")
        try:
            with path.open("x", encoding="utf8", newline="\n") as file:
                file.write("\n".join(lines) + "\n")
        except FileExistsError:
            continue
        return path
    raise FileExistsError("诊断报告文件名已被占用，请稍后重试")
