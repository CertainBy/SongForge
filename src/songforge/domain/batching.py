"""Deterministic fixed-batch bin packing for ``Output/Bxxxx/`` directories.

Because Shengyu's folder picker (``webkitdirectory``) scans recursively and enforces
a hard ceiling of 100 songs and 1 GiB (1,073,741,824 bytes) per selection, SongForge
assigns every published song to a numbered batch folder (``B0001``, ``B0002``, ...)
from the very first release without reshuffling untouched songs.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass

from songforge.domain import shengyu


class BatchAllocationError(ValueError):
    """Raised when a single song suite cannot fit in any valid Shengyu batch."""


@dataclass(frozen=True, slots=True)
class BatchSlot:
    """Snapshot of a numbered output batch and the actual byte sizes of its songs."""

    batch_id: str
    songs: dict[str, int]

    @property
    def song_count(self) -> int:
        return len(self.songs)

    @property
    def total_bytes(self) -> int:
        return sum(self.songs.values())


@dataclass(frozen=True, slots=True)
class BatchAllocationDecision:
    batch_id: str
    created_new_batch: bool
    moved_from_batch_id: str | None
    projected_song_count: int
    projected_total_bytes: int


def _batch_number(batch_id: str) -> int:
    if batch_id.startswith("B") and batch_id[1:].isdigit():
        number = int(batch_id[1:])
        if number > 0:
            return number
    raise BatchAllocationError(f"无效的批次编号格式: {batch_id}")


def format_batch_id(number: int) -> str:
    return f"B{number:04d}"


def allocate_batch(
    existing_batches: Sequence[BatchSlot],
    *,
    song_id: str,
    suite_bytes: int,
    reserved_batches: Collection[str] = (),
) -> BatchAllocationDecision:
    """Assign ``song_id`` with ``suite_bytes`` into a valid Shengyu batch slot.

    Batches listed in ``reserved_batches`` (e.g. abnormal, missing, linked, or unknown
    on-disk batch directories) are never allocated into and their numbers are skipped
    when creating a new batch.
    """
    max_songs = shengyu.SHENGYU_MAX_BATCH_SONGS
    max_bytes = shengyu.SHENGYU_MAX_BATCH_BYTES

    if suite_bytes <= 0:
        raise BatchAllocationError("待发布歌曲套件字节数必须大于 0")
    if suite_bytes > max_bytes:
        raise BatchAllocationError(
            f"单首歌曲输出体积 {suite_bytes} B 超过单批 1 GiB 上限"
        )

    reserved_numbers = {_batch_number(batch_id) for batch_id in reserved_batches}
    ordered = sorted(existing_batches, key=lambda b: _batch_number(b.batch_id))

    current_batch: BatchSlot | None = None
    for slot in ordered:
        if song_id in slot.songs:
            current_batch = slot
            break

    # 1. If republishing an existing song, try keeping it in its current batch first
    if current_batch is not None and _batch_number(current_batch.batch_id) not in reserved_numbers:
        adjusted_bytes = current_batch.total_bytes - current_batch.songs[song_id] + suite_bytes
        if current_batch.song_count <= max_songs and adjusted_bytes <= max_bytes:
            return BatchAllocationDecision(
                batch_id=current_batch.batch_id,
                created_new_batch=False,
                moved_from_batch_id=None,
                projected_song_count=current_batch.song_count,
                projected_total_bytes=adjusted_bytes,
            )

    # 2. Otherwise fit into the earliest healthy existing batch with capacity
    for slot in ordered:
        if _batch_number(slot.batch_id) in reserved_numbers:
            continue
        if current_batch is not None and slot.batch_id == current_batch.batch_id:
            continue
        projected_count = slot.song_count + 1
        projected_bytes = slot.total_bytes + suite_bytes
        if projected_count <= max_songs and projected_bytes <= max_bytes:
            return BatchAllocationDecision(
                batch_id=slot.batch_id,
                created_new_batch=False,
                moved_from_batch_id=current_batch.batch_id if current_batch else None,
                projected_song_count=projected_count,
                projected_total_bytes=projected_bytes,
            )

    # 3. Allocate the next sequential batch number past all existing and reserved batches
    occupied_numbers = {_batch_number(slot.batch_id) for slot in ordered} | reserved_numbers
    next_number = (max(occupied_numbers) + 1) if occupied_numbers else 1
    return BatchAllocationDecision(
        batch_id=format_batch_id(next_number),
        created_new_batch=True,
        moved_from_batch_id=current_batch.batch_id if current_batch else None,
        projected_song_count=1,
        projected_total_bytes=suite_bytes,
    )
