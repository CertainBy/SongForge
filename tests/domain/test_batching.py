"""Tests for deterministic fixed-batch bin-packing under Output/Bxxxx/."""

from __future__ import annotations

import pytest

from songforge.domain.batching import BatchAllocationError, BatchSlot, allocate_batch
from songforge.domain.shengyu import SHENGYU_MAX_BATCH_BYTES, SHENGYU_MAX_BATCH_SONGS


def test_first_song_allocates_b0001() -> None:
    decision = allocate_batch([], song_id="song-1", suite_bytes=20_000_000)
    assert decision.batch_id == "B0001"
    assert decision.created_new_batch is True
    assert decision.moved_from_batch_id is None


def test_respects_100_song_hard_limit_by_spilling_to_b0002() -> None:
    full_slot = BatchSlot(
        batch_id="B0001",
        songs={f"s-{i}": 1_000_000 for i in range(SHENGYU_MAX_BATCH_SONGS)},
    )
    decision = allocate_batch([full_slot], song_id="s-100", suite_bytes=1_000_000)
    assert decision.batch_id == "B0002"
    assert decision.created_new_batch is True


def test_respects_1gib_hard_limit_exact_boundary() -> None:
    slot = BatchSlot(batch_id="B0001", songs={"s-1": SHENGYU_MAX_BATCH_BYTES - 100})
    exact_fit = allocate_batch([slot], song_id="s-2", suite_bytes=100)
    assert exact_fit.batch_id == "B0001"

    overflow = allocate_batch([slot], song_id="s-2", suite_bytes=101)
    assert overflow.batch_id == "B0002"
    assert overflow.created_new_batch is True


def test_republish_deducts_old_size_and_stays_in_place_without_shuffling() -> None:
    slot1 = BatchSlot(
        batch_id="B0001",
        songs={"s-1": 600_000_000, "s-2": 450_000_000},
    )
    # Without deducting old 600MB, 610MB would overflow 1GiB; deducting keeps s-1 in B0001!
    decision = allocate_batch([slot1], song_id="s-1", suite_bytes=610_000_000)
    assert decision.batch_id == "B0001"
    assert decision.moved_from_batch_id is None


def test_republish_moves_only_target_song_when_grown_past_batch_capacity() -> None:
    slot1 = BatchSlot(
        batch_id="B0001",
        songs={"s-1": 500_000_000, "s-2": 500_000_000},
    )
    decision = allocate_batch([slot1], song_id="s-1", suite_bytes=600_000_000)
    assert decision.batch_id == "B0002"
    assert decision.moved_from_batch_id == "B0001"
    assert decision.created_new_batch is True


def test_rejects_single_song_exceeding_entire_batch_budget() -> None:
    with pytest.raises(BatchAllocationError):
        allocate_batch([], song_id="huge", suite_bytes=SHENGYU_MAX_BATCH_BYTES + 1)


def test_reserved_batches_are_skipped_and_never_collided_with() -> None:
    # Fresh DB with existing B0001 on disk -> allocates B0002
    d1 = allocate_batch([], song_id="s-1", suite_bytes=10_000, reserved_batches={"B0001"})
    assert d1.batch_id == "B0002"
    assert d1.created_new_batch is True

    # B0001 abnormal/reserved, B0002 healthy with space -> continues using B0002
    slot2 = BatchSlot(batch_id="B0002", songs={"s-existing": 10_000})
    d2 = allocate_batch([slot2], song_id="s-2", suite_bytes=10_000, reserved_batches={"B0001"})
    assert d2.batch_id == "B0002"
    assert d2.created_new_batch is False

    # B0001 healthy & full, B0002 abnormal/reserved -> skips B0002 and creates B0003
    full1 = BatchSlot(
        batch_id="B0001",
        songs={f"s-{i}": 1000 for i in range(SHENGYU_MAX_BATCH_SONGS)},
    )
    d3 = allocate_batch([full1], song_id="s-new", suite_bytes=10_000, reserved_batches={"B0002"})
    assert d3.batch_id == "B0003"
    assert d3.created_new_batch is True

    # Even if a reserved batch is passed in existing_batches, allocator never picks it
    bad1 = BatchSlot(batch_id="B0001", songs={"s-1": 10_000})
    d4 = allocate_batch([bad1], song_id="s-1", suite_bytes=10_000, reserved_batches={"B0001"})
    assert d4.batch_id == "B0002"
    assert d4.moved_from_batch_id == "B0001"


def test_rejects_zero_batch_number() -> None:
    with pytest.raises(BatchAllocationError):
        allocate_batch([], song_id="s-1", suite_bytes=1000, reserved_batches={"B0000"})
