"""Revisioned manual edits. Queries return candidates, never overwrite locked lyrics."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from songforge.adapters import lrclib
from songforge.domain.models import ArtifactRole as R
from songforge.domain.models import LyricsSource, PitchSource, ReviewFlag, SongMetadata
from songforge.domain.protocol import ResearchLyricsCommand, ReviewDetailEvent, SaveReviewCommand
from songforge.domain.shengyu import build_safe_stem, validate_lrc_content
from songforge.domain.workspace import managed_child
from songforge.pipeline.runner import LYRIC_FLAGS, artifact
from songforge.storage.db import Database, verified
from songforge.storage.release import PITCH_FLAGS, ReleaseError, publish

_REASONS = {
    ReviewFlag.PITCH_EXTRACTION_FAILED: "无可用音符",
    ReviewFlag.PITCH_LOW_CONFIDENCE: "置信度低",
    ReviewFlag.PITCH_LOW_COVERAGE: "覆盖率低",
    ReviewFlag.PITCH_UNSTABLE: "音高不稳定或八度跳变过多",
}


def detail(db: Database, sid: str, request_id: str) -> ReviewDetailEvent:
    song = db.song(sid)
    records = db.artifacts(sid, song.revision)
    s = song.summary
    text = ""
    if R.LYRICS in records:
        if not verified(records[R.LYRICS]):
            raise ValueError("歌词文件已变更，请恢复原文件")
        text = Path(records[R.LYRICS].path).read_text(encoding="utf-8-sig")
    info = [_REASONS[f] for f in s.review_flags if f in _REASONS]
    if s.pitch_source == PitchSource.OMITTED_BY_USER:
        info.append("已手动去掉旋律参考")
    if song.pitch_metrics_json:
        m = json.loads(song.pitch_metrics_json)
        info.append(
            f"音符 {m['note_count']} 个，有声 {m['voiced_seconds']:.1f} 秒，"
            f"全曲覆盖 {m['total_coverage']:.1%}，活跃覆盖 {m['active_coverage']:.1%}，"
            f"稳定率 {m['stability_ratio']:.1%}，平均置信度 {m['mean_confidence']:.1%}，"
            f"八度跳变 {m.get('octave_rate', 0):.1%}"
        )
    return ReviewDetailEvent(
        request_id,
        sid,
        s.artist,
        s.title,
        text,
        "。".join(info) or "暂无音高分析",
        records[R.VOCALS].path if R.VOCALS in records else None,
        records[R.ORIGINAL].path if R.ORIGINAL in records else s.source_path,
        str(db.workspace.review_dir / sid),
        records[R.ACCOMPANIMENT].path if R.ACCOMPANIMENT in records else None,
        revision=song.revision,
    )


def _editable(song):
    if song.summary.hard_errors or song.summary.draft_status not in {
        "review",
        "ready",
        "published",
    }:
        raise ReleaseError("请先完成处理并确保文件通过基本校验")


def research_lyrics(
    db: Database, cmd: ResearchLyricsCommand, *, check=lambda: None
) -> ReviewDetailEvent:
    song = db.song(cmd.song_id)
    _editable(song)
    meta = SongMetadata(cmd.artist.strip(), cmd.title.strip(), song.album, song.duration_sec)
    if not meta.title:
        raise ValueError("请输入歌名")
    check()
    match = lrclib.lookup_lyrics(meta)
    check()
    if not match:
        raise ValueError("未找到匹配的同步歌词，已保留原歌词")
    event = detail(db, cmd.song_id, cmd.request_id)
    return replace(
        event,
        artist=meta.artist,
        title=meta.title,
        lyrics_text=match.synced_lyrics,
        pitch_summary_zh="已查到新的在线歌词，保存前建议试听校对。" + event.pitch_summary_zh,
    )


def save_review(db: Database, cmd: SaveReviewCommand, *, check=lambda: None):
    sid = cmd.song_id
    song = db.song(sid)
    _editable(song)
    if cmd.expected_revision is not None and cmd.expected_revision != song.revision:
        raise ReleaseError("校对内容已更新，请保留当前编辑并重新打开这首歌")
    approve = cmd.publish_now and not cmd.force_publish
    draft = not (cmd.publish_now or cmd.force_publish)
    flags = list(song.summary.review_flags)
    updates = {}
    if cmd.artist is not None or cmd.title is not None:
        artist = song.summary.artist if cmd.artist is None else cmd.artist.strip()
        title = song.summary.title if cmd.title is None else cmd.title.strip()
        if not title:
            raise ValueError("请输入歌名")
        if (artist, title) != (song.summary.artist, song.summary.title):
            updates.update(
                artist=artist,
                title=title,
                safe_stem=build_safe_stem(artist, title, existing_stems=db.stems(sid)),
            )
        if artist and approve:
            flags = [f for f in flags if f != ReviewFlag.METADATA_AMBIGUOUS]
    text = None
    if cmd.lyrics_text is not None:
        text = cmd.lyrics_text.removeprefix("\ufeff")
        issues = validate_lrc_content(text, song.duration_sec)
        if issues and (not draft or any(issue.code == "LRC_TOO_LARGE" for issue in issues)):
            raise ValueError(issues[0].message_zh)
        if issues:
            # A partial edit stays in Review. It cannot enable the force-publish action.
            if ReviewFlag.LYRICS_MISSING not in flags:
                flags.append(ReviewFlag.LYRICS_MISSING)
        else:
            flags = [f for f in flags if f != ReviewFlag.LYRICS_MISSING]
        if approve:
            flags = [f for f in flags if f not in LYRIC_FLAGS]
        updates.update(
            lyrics_source=LyricsSource.MANUAL,
            manual_lyrics_locked=True,
            lyrics_state="review" if LYRIC_FLAGS.intersection(flags) else "done",
        )
    elif not draft and not verified(db.artifacts(sid).get(R.LYRICS)):
        raise ReleaseError("请先补充有效的同步歌词再发布")
    if cmd.pitch_action not in {"keep", "omit", "unchanged"}:
        raise ValueError("无效的旋律操作")
    if draft:
        # Saving a preference is not approval. Keep the actual reference and
        # review reasons until a separate per-song action authorizes publication.
        if ReviewFlag.MANUAL_DRAFT not in flags:
            flags.append(ReviewFlag.MANUAL_DRAFT)
        updates.update(draft_pitch_action=cmd.pitch_action)
    elif approve:
        flags = [f for f in flags if f != ReviewFlag.MANUAL_DRAFT]
        updates.update(draft_pitch_action="unchanged")
    if not draft and cmd.pitch_action in {"keep", "omit"}:
        omit = cmd.pitch_action == "omit"
        if not omit and not verified(db.artifacts(sid).get(R.PITCH_REFERENCE)):
            raise ValueError("无可用参考，请选择去掉旋律参考")
        if approve:
            flags = [f for f in flags if f not in PITCH_FLAGS]
        updates.update(
            manual_pitch_locked=True,
            pitch_state="omitted" if omit else "done",
            pitch_source=PitchSource.OMITTED_BY_USER if omit else PitchSource.MANUAL,
        )
    if approve and flags:
        raise ReleaseError("请先处理剩余的待校对项")
    check()
    if updates:
        with db.conn:
            rev = db.fork(sid)
            if text is not None:
                path = managed_child(db.workspace.review_dir, sid, str(rev), "manual.lrc")
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("xb") as output:
                    output.write(text.encode("utf8"))
                db.put(
                    artifact(
                        sid,
                        rev,
                        R.LYRICS,
                        path,
                        source=LyricsSource.MANUAL,
                        manual=True,
                        parents={"source": song.summary.input_sha256},
                    )
                )
            if not draft and cmd.pitch_action == "omit":
                db.discard(sid, rev, R.PITCH_REFERENCE)
            if not draft and cmd.pitch_action == "keep":
                item = db.artifacts(sid, rev)[R.PITCH_REFERENCE]
                db.put(replace(item, manual_locked=True, source=PitchSource.MANUAL))
            db.update(
                sid,
                manual_draft=True,
                review_flags=flags,
                draft_status="review" if flags else "ready",
                status_message_zh="已保存草稿，请单曲确认发布" if draft else "已保存修改",
                **updates,
            )
    if cmd.publish_now or cmd.force_publish:
        publish(db, sid, force=cmd.force_publish, check=check)
    return db.song(sid).summary
