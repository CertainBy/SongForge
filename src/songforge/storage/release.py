"""Validate and swap whole suites. Only a committed SQLite journal owns the new directory."""

from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path
from uuid import uuid4

from songforge.domain.batching import allocate_batch
from songforge.domain.models import ArtifactRole as R
from songforge.domain.models import PitchNote, ReviewFlag, SongDraftStatus
from songforge.domain.shengyu import (
    derive_suite_filenames,
    serialize_compact_reference,
    validate_song_suite,
)
from songforge.storage.db import Database, digest, verified
from songforge.storage.reconcile import is_link, reconcile_batches, record_published_files

PITCH_FLAGS = frozenset(f for f in ReviewFlag if f.name.startswith("PITCH_"))


class ReleaseError(ValueError):
    pass


def _hashes(folder):
    if is_link(folder):
        raise ReleaseError("拒绝跟随发布目录链接")
    values = {}
    for item in folder.iterdir():
        if not item.is_file() or is_link(item):
            raise ReleaseError("发布目录含有未管理的文件")
        values[item.name] = digest(item)
    return values


def _checked(base: Path, relative: str):
    path = base / relative
    if Path(relative).is_absolute() or not path.resolve().is_relative_to(base.resolve()):
        raise ReleaseError("发布路径越界")
    return path


def _withhold_pitch(summary):
    return bool(PITCH_FLAGS.intersection(summary.review_flags)) or (
        ReviewFlag.MANUAL_DRAFT in summary.review_flags and summary.draft_pitch_action == "omit"
    )


def _suite_paths(db, sid, *, omit_unconfirmed: bool, allow_missing_lyrics: bool = False):
    song = db.song(sid)
    records = db.artifacts(sid)
    if R.ORIGINAL not in records or R.ACCOMPANIMENT not in records:
        raise ReleaseError("缺少原唱或伴奏")
    if R.LYRICS not in records and not allow_missing_lyrics:
        raise ReleaseError("缺少同步歌词")
    ok_ref = not (omit_unconfirmed and _withhold_pitch(song.summary))
    names = derive_suite_filenames(
        song.safe_stem,
        Path(records[R.ORIGINAL].path).suffix,
        Path(records[R.ACCOMPANIMENT].path).suffix,
        include_lyrics=R.LYRICS in records,
        include_reference=ok_ref and R.PITCH_REFERENCE in records,
    )
    return {
        r: (records[r], name)
        for r, name in (
            (R.ORIGINAL, names.original),
            (R.ACCOMPANIMENT, names.accompaniment),
            (R.LYRICS, names.lyrics),
            (R.PITCH_REFERENCE, names.reference),
        )
        if name
    }


def published_intact(db: Database, sid: str) -> bool:
    """Check the actual release as well as the draft before skipping a rerun."""
    song = db.song(sid)
    row = db.conn.execute("SELECT * FROM batches WHERE song_id=?", (sid,)).fetchone()
    if not row or row["stem"] != sid or song.revision != song.summary.published_revision:
        return False
    ws = db.workspace
    if is_link(ws.output_dir):
        return False
    batch_dir = _checked(ws.output_dir, row["batch_id"])
    if is_link(batch_dir) or not batch_dir.is_dir():
        return False
    folder = _checked(ws.output_dir, str(Path(row["batch_id"]) / row["stem"]))
    if is_link(folder) or not folder.is_dir():
        return False
    try:
        expected = {
            name: item.sha256
            for item, name in _suite_paths(db, sid, omit_unconfirmed=True).values()
        }
        return expected == json.loads(row["hashes"]) == _hashes(folder)
    except (ReleaseError, OSError, ValueError):
        return False


def validate_draft(
    db,
    sid,
    *,
    stage=None,
    omit_unconfirmed=False,
    allow_missing_lyrics: bool = False,
):
    """Verify immutable bytes, then re-probe the actual staged audio before publishing."""
    # Even a low-confidence reference must pass hard validation before it can
    # be withheld from a forced export. An explicit manual omission removes it.
    selected = _suite_paths(
        db,
        sid,
        omit_unconfirmed=False,
        allow_missing_lyrics=allow_missing_lyrics,
    )
    hidden = omit_unconfirmed and _withhold_pitch(db.song(sid).summary)
    paths = {}
    hashes = {}
    for role, (record, name) in selected.items():
        if not verified(record):
            raise ReleaseError(f"{role} 文件缺失或已被修改，请重新处理")
        p = Path(record.path)
        if role == R.PITCH_REFERENCE and hidden:
            paths[role] = p
            continue
        if stage:
            target = _checked(stage, name)
            shutil.copyfile(p, target)
            p = target
            if digest(p) != record.sha256:
                raise ReleaseError("发布副本指纹不匹配")
        paths[role] = p
        hashes[name] = record.sha256
    original = db.probe_audio(paths[R.ORIGINAL])
    backing = db.probe_audio(paths[R.ACCOMPANIMENT])
    text = None
    if R.LYRICS in paths:
        try:
            text = paths[R.LYRICS].read_bytes().decode("utf8")
        except UnicodeDecodeError as exc:
            raise ReleaseError("同步歌词文件不是有效的 UTF-8 编码") from exc
    notes = None
    if R.PITCH_REFERENCE in paths:
        raw = paths[R.PITCH_REFERENCE].read_bytes()
        try:
            notes = [PitchNote(**n) for n in json.loads(raw)]
        except (ValueError, TypeError) as exc:
            raise ReleaseError("旋律参考格式不规范") from exc
        if raw != serialize_compact_reference(notes):
            raise ReleaseError("旋律参考格式不规范")
    report = validate_song_suite(
        original=original,
        accompaniment=backing,
        lrc_text=text,
        reference_notes=notes,
        review_flags=db.song(sid).summary.review_flags,
    )
    if report.has_hard_errors:
        raise ReleaseError("、".join(issue.message_zh for issue in report.hard_errors))
    return hashes, report


def _remove_empty_untracked_batch_dir(db: Database, batch_dir: Path) -> None:
    ws = db.workspace
    if (
        batch_dir == ws.output_dir
        or not batch_dir.exists()
        or is_link(batch_dir)
        or not batch_dir.is_dir()
    ):
        return
    if db.conn.execute("SELECT 1 FROM batches WHERE batch_id=?", (batch_dir.name,)).fetchone():
        return
    try:
        if not any(batch_dir.iterdir()):
            batch_dir.rmdir()
    except OSError:
        pass


def _rollback(db, row):
    ws = db.workspace
    if not re.fullmatch(r"[a-f0-9]{32}", row["release_id"]):
        raise ReleaseError("发布日志编号无效")
    stage = _checked(ws.work_dir, row["release_id"])
    target = _checked(ws.output_dir, row["new_path"])
    old = _checked(ws.output_dir, row["old_path"]) if row["old_path"] else None
    archive = _checked(ws.archive_dir, row["archive"])
    # A missing staging path can mean the new suite was already renamed into place.
    # After an interrupted rollback archive may already have been restored.
    if not stage.exists() and target.exists() and (old is None or archive.exists()):
        if _hashes(target) != json.loads(row["hashes"]):
            raise ReleaseError("待恢复套件已被外部修改，已保留归档")
        target.rename(stage)
    if old and archive.exists():
        if is_link(old) or old.exists():
            raise ReleaseError("旧发布位置被占用，归档已保留")
        old.parent.mkdir(parents=True, exist_ok=True)
        archive.rename(old)
    _remove_empty_untracked_batch_dir(db, target.parent)
    with db.conn:
        db.conn.execute(
            "UPDATE release_journal SET state='rolled_back' WHERE release_id=?",
            (row["release_id"],),
        )
        sid = row["song_id"]
        if db.song(sid).summary.manual_draft:
            db.update(
                sid, draft_status="review",
                status_message_zh="发布已回滚，已保留人工草稿，请单曲重试",
            )
        else:
            db.update(sid, draft_status="failed", hard_errors=["发布事务已回滚，请重试"])
    if stage.exists():
        shutil.rmtree(stage)


def reconcile_startup(db: Database):
    for row in db.conn.execute("SELECT * FROM release_journal WHERE state='prepared'").fetchall():
        _rollback(db, row)
    with db.conn:
        db.conn.execute("""UPDATE tasks SET status='cancelled',error='上次任务中断',
            finished_at=CURRENT_TIMESTAMP WHERE status IN ('queued','running')""")
        db.conn.execute("""UPDATE songs SET draft_status='pending',
            separation_state=CASE WHEN separation_state='running' THEN 'pending'
                ELSE separation_state END,
            lyrics_state=CASE WHEN lyrics_state='running' THEN 'pending' ELSE lyrics_state END,
            pitch_state=CASE WHEN pitch_state='running' THEN 'pending' ELSE pitch_state END,
            status_message_zh='上次处理被中断，点击开始可继续'
            WHERE draft_status IN ('processing','publishing')""")
    # Only remove our own orphaned workspaces. Never traverse user-provided links.
    if db.workspace.work_dir.exists() and not is_link(db.workspace.work_dir):
        for p in db.workspace.work_dir.iterdir():
            if (
                re.fullmatch(r"[0-9a-f]{32}|asr-[\w-]{8}", p.name)
                and p.is_dir()
                and not is_link(p)
            ):
                shutil.rmtree(p)
    reconcile_batches(db)


def _commit(db, sid, revision, batch_id, size, hashes, original_sha, rid, forced):
    with db.conn:
        db.conn.execute(
            """INSERT INTO batches VALUES(?,?,?,?,?) ON CONFLICT(song_id) DO UPDATE SET
                batch_id=excluded.batch_id, stem=excluded.stem, size_bytes=excluded.size_bytes,
                hashes=excluded.hashes""",
            (batch_id, sid, sid, size, json.dumps(hashes)),
        )
        db.update(
            sid,
            published_revision=revision,
            published_batch_id=batch_id,
            published_original_sha256=original_sha,
            draft_status="published",
            forced_publish=forced,
            manual_draft=False,
            progress_pct=100,
            status_message_zh="已发布至批次 " + batch_id,
        )
        db.conn.execute("UPDATE release_journal SET state='committed' WHERE release_id=?", (rid,))


def publish(db: Database, sid: str, *, force=False, check=lambda: None):
    song = db.song(sid)
    s = song.summary
    if s.hard_errors or s.draft_status not in (
        SongDraftStatus.REVIEW,
        SongDraftStatus.READY,
        SongDraftStatus.PUBLISHED,
    ):
        raise ReleaseError("当前草稿未通过硬质检，暂时无法发布")
    if s.review_flags and not force:
        raise ReleaseError("请先确认待校对项再发布")
    ws = db.workspace
    audit = reconcile_batches(db)
    if audit.output_root_error:
        raise ReleaseError(audit.output_root_error)

    old_row = db.conn.execute("SELECT * FROM batches WHERE song_id=?", (sid,)).fetchone()
    old = None
    if old_row:
        old_batch_id = old_row["batch_id"]
        old_batch_dir = _checked(ws.output_dir, old_batch_id)
        if is_link(old_batch_dir):
            raise ReleaseError(
                f"已发布批次 {old_batch_id} 为链接，已保留原样并拒绝覆盖或移动"
            )
        if old_batch_dir.exists() and not old_batch_dir.is_dir():
            raise ReleaseError(
                f"已发布批次 {old_batch_id} 不是有效目录，已保留原样并拒绝覆盖或移动"
            )
        old_candidate = _checked(ws.output_dir, str(Path(old_batch_id) / old_row["stem"]))
        if is_link(old_candidate):
            raise ReleaseError("已发布目录有外部修改，已保留原文件")
        if old_candidate.exists():
            if not old_candidate.is_dir():
                raise ReleaseError("已发布目录有外部修改，已保留原文件")
            try:
                old_hashes = _hashes(old_candidate)
            except (ReleaseError, OSError) as exc:
                raise ReleaseError("已发布目录有外部修改，已保留原文件") from exc
            if old_hashes != json.loads(old_row["hashes"]):
                raise ReleaseError("已发布目录有外部修改，已保留原文件")
            if old_batch_id in audit.blocked_batches:
                raise ReleaseError(
                    f"所属批次 {old_batch_id} 存在异常，已保留原样且不能覆盖或移动其中内容"
                )
            old = old_candidate

    rid = uuid4().hex
    stage = ws.work_dir / rid
    stage.mkdir()
    created_batch_dir = False
    target_batch_dir: Path | None = None
    try:
        hashes, _ = validate_draft(
            db,
            sid,
            stage=stage,
            omit_unconfirmed=True,
            allow_missing_lyrics=False,
        )
        size = sum(p.stat().st_size for p in stage.iterdir())
        batch = allocate_batch(
            audit.usable_slots,
            song_id=sid,
            suite_bytes=size,
            reserved_batches=audit.blocked_batches,
        ).batch_id
        target_batch_dir = _checked(ws.output_dir, batch)
        if is_link(target_batch_dir):
            raise ReleaseError(f"目标批次 {batch} 为链接，已跳过并拒绝发布")
        target = _checked(ws.output_dir, str(Path(batch) / sid))
        if target != old and (is_link(target) or target.exists()):
            raise ReleaseError("发布目标被占用")
        created_batch_dir = not target_batch_dir.exists()
        target_batch_dir.mkdir(parents=True, exist_ok=True)
        archive = ws.archive_dir / f"{sid}_rev{s.published_revision or 0}_{time.time_ns()}"
        original = db.artifacts(sid)[R.ORIGINAL].sha256
        check()
        if old == target and hashes == json.loads(old_row["hashes"]):
            _commit(
                db,
                sid,
                song.revision,
                batch,
                size,
                hashes,
                original,
                rid,
                bool(force and s.review_flags),
            )
            record_published_files(db, target, hashes)
            shutil.rmtree(stage)
            if audit.warnings:
                reconcile_batches(db)
            return
        with db.conn:
            db.conn.execute(
                """INSERT INTO release_journal(release_id,song_id,revision,old_path,
                new_path,archive,hashes,state) VALUES(?,?,?,?,?,?,?,'prepared')""",
                (
                    rid,
                    sid,
                    song.revision,
                    str(old.relative_to(ws.output_dir)) if old else None,
                    str(target.relative_to(ws.output_dir)),
                    archive.name,
                    json.dumps(hashes),
                ),
            )
            db.update(sid, draft_status="publishing")
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        if created_batch_dir and target_batch_dir is not None:
            _remove_empty_untracked_batch_dir(db, target_batch_dir)
        raise
    try:
        if old:
            old.rename(archive)
        stage.rename(target)
        _commit(
            db,
            sid,
            song.revision,
            batch,
            size,
            hashes,
            original,
            rid,
            bool(force and s.review_flags),
        )
        record_published_files(db, target, hashes)
        if audit.warnings:
            reconcile_batches(db)
    except Exception:
        row = db.conn.execute("SELECT * FROM release_journal WHERE release_id=?", (rid,)).fetchone()
        if row["state"] == "prepared":
            _rollback(db, row)
        raise


def delete_song(db: Database, sid: str) -> str:
    """Remove an unpublished song record and its internal staging folders.

    Never modifies or deletes original input files or published suites in ``Output/``.
    """
    song = db.song(sid)
    summary = song.summary
    if summary.draft_status in (SongDraftStatus.PROCESSING, SongDraftStatus.PUBLISHING):
        raise ReleaseError("正在处理的歌曲无法删除，请先停止任务")
    has_batch = (
        db.conn.execute("SELECT 1 FROM batches WHERE song_id=?", (sid,)).fetchone() is not None
    )
    has_prepared = (
        db.conn.execute(
            "SELECT 1 FROM release_journal WHERE song_id=? AND state='prepared'", (sid,)
        ).fetchone()
        is not None
    )
    if (
        summary.published_revision is not None
        or summary.published_batch_id
        or has_batch
        or has_prepared
    ):
        raise ReleaseError("已发布的歌曲记录无法直接删除，请修复后重试或保留记录")
    with db.conn:
        db.conn.execute("DELETE FROM tasks WHERE song_id=?", (sid,))
        db.conn.execute("DELETE FROM artifacts WHERE song_id=?", (sid,))
        db.conn.execute("DELETE FROM release_journal WHERE song_id=?", (sid,))
        db.conn.execute("DELETE FROM songs WHERE song_id=?", (sid,))
    for base in (db.workspace.review_dir, db.workspace.vocals_dir):
        if not base.exists() or is_link(base):
            continue
        try:
            folder = _checked(base, sid)
        except ReleaseError:
            continue
        if folder.exists() and folder.is_dir() and not is_link(folder):
            shutil.rmtree(folder, ignore_errors=True)
    return summary.display_name
