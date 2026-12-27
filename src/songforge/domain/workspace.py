"""Portable single-directory layout and input-exclusion rules for SongForge."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def is_link(path: Path | os.DirEntry[str]) -> bool:
    """A directory junction on Windows is not reported as a symbolic link."""
    return path.is_symlink() or path.is_junction()


def managed_child(base: Path, *parts: str) -> Path:
    """Validate every component from a managed workspace directory to a write target."""
    relative = Path(*parts)
    if relative.anchor or not relative.parts or ".." in relative.parts:
        raise ValueError("工作目录路径越界")
    path = base
    if is_link(path):
        raise ValueError("拒绝写入符号链接或目录联接")
    for part in relative.parts:
        path = path / part
        if is_link(path):
            raise ValueError("拒绝写入符号链接或目录联接")
    return path


@dataclass(frozen=True, slots=True)
class PortableWorkspace:
    """Resolved layout of a portable SongForge installation directory."""

    root: Path

    @property
    def input_dir(self) -> Path:
        return self.root / "Input"

    @property
    def output_dir(self) -> Path:
        return self.root / "Output"

    @property
    def review_dir(self) -> Path:
        return self.root / "Review"

    @property
    def vocals_dir(self) -> Path:
        return self.root / "Vocals"

    @property
    def models_dir(self) -> Path:
        return self.root / "Models"

    @property
    def config_dir(self) -> Path:
        return self.root / "Config"

    @property
    def cache_dir(self) -> Path:
        return self.root / "Cache"

    @property
    def work_dir(self) -> Path:
        return self.root / "Work"

    @property
    def archive_dir(self) -> Path:
        return self.root / "Archive"

    @property
    def logs_dir(self) -> Path:
        return self.root / "Logs"

    @property
    def runtime_dir(self) -> Path:
        return self.root / "Runtime"

    @property
    def db_path(self) -> Path:
        return self.config_dir / "songforge.db"

    @property
    def config_path(self) -> Path:
        return self.config_dir / "config.json"

    def all_directories(self) -> tuple[Path, ...]:
        return (
            self.input_dir,
            self.output_dir,
            self.review_dir,
            self.vocals_dir,
            self.models_dir,
            self.config_dir,
            self.cache_dir,
            self.work_dir,
            self.archive_dir,
            self.logs_dir,
            self.runtime_dir,
        )

    def excluded_input_roots(self) -> tuple[Path, ...]:
        """Internal managed directories that must never be re-ingested as inputs."""
        return (
            self.output_dir,
            self.review_dir,
            self.vocals_dir,
            self.models_dir,
            self.config_dir,
            self.cache_dir,
            self.work_dir,
            self.archive_dir,
            self.logs_dir,
            self.runtime_dir,
        )

    def ensure_directories(self) -> None:
        for directory in self.all_directories():
            directory.mkdir(parents=True, exist_ok=True)

    def batch_dir(self, batch_id: str) -> Path:
        return self.output_dir / batch_id

    def is_excluded_input_path(self, candidate: Path) -> bool:
        """Return True if ``candidate`` resolves inside any managed non-input directory."""
        resolved_candidate = os.path.normcase(os.path.realpath(candidate))
        for excluded in self.excluded_input_roots():
            resolved_excluded = os.path.normcase(os.path.realpath(excluded))
            try:
                if os.path.commonpath([resolved_candidate, resolved_excluded]) == resolved_excluded:
                    return True
            except ValueError:
                # Different Windows drive letters can never share a commonpath
                continue
        return False
