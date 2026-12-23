"""Disk-vs-SQLite reconciliation for ``Output/Bxxxx/`` import batches.

Verifies ``Output/`` against SQLite without following symlinks or directory junctions,
caches OS metadata fingerprints to avoid re-reading GiB of untouched audio on every
publish, and exposes persistent Simplified Chinese warnings via ``db.batch_warnings``.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from weakref import WeakKeyDictionary

from songforge.domain import shengyu
from songforge.domain.batching import BatchSlot, format_batch_id
from songforge.storage.db import Database, digest

_BATCH_NAME_RE = re.compile(r"[Bb]([0-9]+)")
_CANONICAL_BATCH_RE = re.compile(r"B[0-9]{4,}")


@dataclass(frozen=True, slots=True)
class _StatFingerprint:
    size: int
    mtime_ns: int
    ctime_ns: int
    ino: int
    dev: int


@dataclass(frozen=True, slots=True)
class BatchReconciliation:
    """Verified batch inventory produced by comparing ``Output/`` on disk with SQLite."""

    usable_slots: tuple[BatchSlot, ...]
    blocked_batches: frozenset[str]
    abnormal_reasons: dict[str, str]
    warnings: tuple[str, ...]
    output_root_error: str | None = None


_FILE_HASH_CACHES: WeakKeyDictionary[Database, dict[str, tuple[_StatFingerprint, str]]] = (
    WeakKeyDictionary()
)


def is_link(path: Path) -> bool:
    """Return True for symlinks or Windows directory junctions without following them."""
    return path.is_symlink() or path.is_junction()


def _cache_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def _fingerprint(st: os.stat_result) -> _StatFingerprint:
    return _StatFingerprint(st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino, st.st_dev)


def _cache_for(db: Database) -> dict[str, tuple[_StatFingerprint, str]]:
    cache = _FILE_HASH_CACHES.get(db)
    if cache is None:
        cache = {}
        _FILE_HASH_CACHES[db] = cache
    return cache


def _cached_digest(
    path: Path,
    st: os.stat_result,
    cache: dict[str, tuple[_StatFingerprint, str]],
) -> tuple[str, str]:
    key = _cache_key(path)
    fp = _fingerprint(st)
    cached = cache.get(key)
    if cached is not None and cached[0] == fp:
        return key, cached[1]
    sha = digest(path)
    cache[key] = (fp, sha)
    return key, sha


def record_published_files(db: Database, folder: Path, hashes: dict[str, str]) -> None:
    """Warm the per-DB metadata fingerprint cache after a freshly committed publish."""
    cache = _cache_for(db)
    for name, sha in hashes.items():
        path = folder / name
        try:
            if is_link(path):
                continue
            st = path.lstat()
        except OSError:
            continue
        cache[_cache_key(path)] = (_fingerprint(st), sha)


def _batch_sort_key(batch_id: str) -> tuple[int, int, str]:
    match = _BATCH_NAME_RE.fullmatch(batch_id)
    if match:
        return (0, int(match.group(1)), batch_id)
    return (1, 0, batch_id)


def _verify_known_batch(
    batch_id: str,
    batch_dir: Path,
    expected_rows: dict[str, sqlite3.Row],
    cache: dict[str, tuple[_StatFingerprint, str]],
    seen_keys: set[str],
) -> tuple[BatchSlot | None, str | None]:
    try:
        children = sorted(batch_dir.iterdir(), key=lambda p: p.name.casefold())
    except OSError:
        return None, f"批次 {batch_id} 无法读取，已跳过并原样保留"

    for child in children:
        if is_link(child):
            return None, f"批次 {batch_id} 包含符号链接或目录联接，已跳过并原样保留"
        if not child.is_dir():
            return None, f"批次 {batch_id} 包含未受管理的文件，已跳过并原样保留"

    disk_dirs = {child.name: child for child in children}
    expected_stems = set(expected_rows)
    if set(disk_dirs) - expected_stems:
        return None, f"批次 {batch_id} 包含数据库未记录的曲目目录，已跳过并原样保留"
    if expected_stems - set(disk_dirs):
        return None, f"批次 {batch_id} 缺少数据库记录的曲目目录，已跳过并原样保留"

    verified_songs: dict[str, int] = {}
    batch_keys: set[str] = set()
    for stem, row in expected_rows.items():
        if Path(stem).name != stem or stem in {".", ".."}:
            return None, f"批次 {batch_id} 存在非法曲目目录名，已跳过并原样保留"
        song_dir = disk_dirs[stem]
        try:
            expected_hashes = json.loads(row["hashes"])
            expected_size = int(row["size_bytes"])
        except (ValueError, TypeError, KeyError):
            return None, f"批次 {batch_id} 数据库记录损坏，已跳过并原样保留"
        if not isinstance(expected_hashes, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in expected_hashes.items()
        ):
            return None, f"批次 {batch_id} 数据库指纹记录无效，已跳过并原样保留"

        try:
            items = sorted(song_dir.iterdir(), key=lambda p: p.name.casefold())
        except OSError:
            return None, f"批次 {batch_id} 曲目目录无法读取，已跳过并原样保留"

        file_map: dict[str, Path] = {}
        for item in items:
            if is_link(item):
                return None, f"批次 {batch_id} 包含符号链接或目录联接，已跳过并原样保留"
            if not item.is_file():
                return None, f"批次 {batch_id} 包含未受管理的目录或文件，已跳过并原样保留"
            file_map[item.name] = item

        if set(file_map) != set(expected_hashes):
            return None, f"批次 {batch_id} 内容与数据库记录不一致，已跳过并原样保留"

        song_bytes = 0
        for name, item in file_map.items():
            try:
                st = item.lstat()
                key, actual_sha = _cached_digest(item, st, cache)
            except OSError:
                return None, f"批次 {batch_id} 音频或配套文件无法读取，已跳过并原样保留"
            batch_keys.add(key)
            song_bytes += st.st_size
            if actual_sha != expected_hashes[name]:
                return None, f"批次 {batch_id} 内容与数据库记录不一致，已跳过并原样保留"

        if song_bytes != expected_size:
            return None, f"批次 {batch_id} 体积与数据库记录不一致，已跳过并原样保留"
        verified_songs[row["song_id"]] = song_bytes

    total_bytes = sum(verified_songs.values())
    if (
        len(verified_songs) > shengyu.SHENGYU_MAX_BATCH_SONGS
        or total_bytes > shengyu.SHENGYU_MAX_BATCH_BYTES
    ):
        return (
            None,
            f"批次 {batch_id} 实际超过单批 100 首或 1 GiB 上限，已跳过并原样保留",
        )

    seen_keys.update(batch_keys)
    return BatchSlot(batch_id=batch_id, songs=verified_songs), None


def reconcile_batches(db: Database) -> BatchReconciliation:
    """Keep the ready-to-import list and warnings in sync with the allocation audit."""
    try:
        audit = _inspect_batches(db)
    except OSError:
        warning = "无法读取输出目录 Output，请检查访问权限。已停止发布"
        audit = BatchReconciliation((), frozenset(), {}, (warning,), warning)
    db.batch_warnings = audit.warnings
    db.unavailable_batches = (
        frozenset(slot.batch_id for slot in db.slots())
        if audit.output_root_error
        else frozenset(audit.abnormal_reasons)
    )
    return audit


def _inspect_batches(db: Database) -> BatchReconciliation:
    output_dir = db.workspace.output_dir
    cache = _cache_for(db)

    if is_link(output_dir):
        warning = "输出目录 Output 为符号链接或目录联接，已拒绝跟随并停止发布"
        return BatchReconciliation(
            usable_slots=(),
            blocked_batches=frozenset(),
            abnormal_reasons={},
            warnings=(warning,),
            output_root_error="拒绝跟随发布目录链接",
        )

    if output_dir.exists() and not output_dir.is_dir():
        warning = "输出路径 Output 不是有效目录，已停止发布"
        return BatchReconciliation(
            usable_slots=(),
            blocked_batches=frozenset(),
            abnormal_reasons={},
            warnings=(warning,),
            output_root_error="输出路径 Output 不是有效目录",
        )

    db_batches: dict[str, dict[str, sqlite3.Row]] = {}
    for row in db.conn.execute(
        "SELECT batch_id, song_id, stem, size_bytes, hashes FROM batches ORDER BY batch_id, song_id"
    ):
        db_batches.setdefault(row["batch_id"], {})[row["stem"]] = row

    disk_batches: dict[str, list[Path]] = {}
    blocked: set[str] = set()
    abnormal_reasons: dict[str, str] = {}
    extra_warnings: list[str] = []

    if output_dir.exists():
        for entry in sorted(output_dir.iterdir(), key=lambda p: p.name.casefold()):
            match = _BATCH_NAME_RE.fullmatch(entry.name)
            if match:
                number = int(match.group(1))
                if number <= 0:
                    extra_warnings.append(
                        f"输出目录 Output 中存在未受管理的项目 {entry.name}，已原样保留"
                    )
                    continue
                canonical = format_batch_id(number)
                if entry.name != canonical:
                    reason = (
                        f"输出目录中存在非标准批次项 {entry.name}，"
                        f"已原样保留并跳过编号 {canonical}"
                    )
                    blocked.add(canonical)
                    abnormal_reasons.setdefault(canonical, reason)
                    continue
                disk_batches.setdefault(canonical, []).append(entry)
            elif is_link(entry):
                extra_warnings.append(
                    f"输出目录 Output 中存在未受管理的链接 {entry.name}，已跳过并原样保留"
                )
            else:
                extra_warnings.append(
                    f"输出目录 Output 中存在未受管理的项目 {entry.name}，已原样保留"
                )

    usable_slots: list[BatchSlot] = []
    seen_keys: set[str] = set()
    all_batch_ids = sorted(
        set(db_batches) | set(disk_batches) | blocked,
        key=_batch_sort_key,
    )

    for batch_id in all_batch_ids:
        if batch_id in blocked:
            continue

        if not _CANONICAL_BATCH_RE.fullmatch(batch_id) or int(batch_id[1:]) <= 0:
            abnormal_reasons[batch_id] = f"数据库存在无效批次编号 {batch_id}，已跳过并保留原样"
            continue

        in_db = batch_id in db_batches
        entries = disk_batches.get(batch_id, [])

        if not in_db:
            entry = entries[0]
            if is_link(entry):
                reason = f"批次 {batch_id} 为符号链接或目录联接，已跳过并原样保留"
            elif not entry.is_dir():
                reason = f"批次 {batch_id} 不是有效目录，已跳过并原样保留"
            else:
                reason = (
                    f"批次 {batch_id} 未在数据库中记录，已跳过并原样保留"
                    "（不会向其发布、覆盖或移动其中内容）"
                )
            blocked.add(batch_id)
            abnormal_reasons[batch_id] = reason
            continue

        if not entries:
            count = len(db_batches[batch_id])
            blocked.add(batch_id)
            abnormal_reasons[batch_id] = (
                f"批次 {batch_id} 在磁盘上缺失（数据库记录 {count} 首），已跳过并原样保留"
            )
            continue

        if len(entries) != 1 or is_link(entries[0]) or not entries[0].is_dir():
            if any(is_link(e) for e in entries):
                reason = f"批次 {batch_id} 为符号链接或目录联接，已跳过并原样保留"
            else:
                reason = f"批次 {batch_id} 不是有效目录，已跳过并原样保留"
            blocked.add(batch_id)
            abnormal_reasons[batch_id] = reason
            continue

        slot, reason = _verify_known_batch(
            batch_id,
            entries[0],
            db_batches[batch_id],
            cache,
            seen_keys,
        )
        if reason is not None or slot is None:
            blocked.add(batch_id)
            abnormal_reasons[batch_id] = reason or f"批次 {batch_id} 异常，已跳过并原样保留"
        else:
            usable_slots.append(slot)

    # Prune cache entries for paths not verified in healthy batches so repaired batches re-verify
    stale_keys = [key for key in cache if key not in seen_keys]
    for key in stale_keys:
        del cache[key]

    ordered_warnings = [
        abnormal_reasons[bid]
        for bid in sorted(abnormal_reasons, key=_batch_sort_key)
    ]
    ordered_warnings.extend(extra_warnings)
    warnings = tuple(dict.fromkeys(ordered_warnings))
    return BatchReconciliation(
        usable_slots=tuple(usable_slots),
        blocked_batches=frozenset(blocked),
        abnormal_reasons=abnormal_reasons,
        warnings=warnings,
    )
