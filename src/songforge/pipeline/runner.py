"""Stage-level reuse, cancellation boundaries and release policy for one song."""

from __future__ import annotations

import json
import shutil
from concurrent.futures import CancelledError
from dataclasses import asdict
from pathlib import Path

from songforge.adapters import catalog, ffmpeg, lrclib
from songforge.domain.models import (
    AccompanimentFormat,
    ArtifactRecord,
    LyricsSource,
    PitchSource,
    ReleasePolicy,
    ReviewFlag,
    SongMetadata,
)
from songforge.domain.models import ArtifactRole as R
from songforge.domain.protocol import WorkerSettings
from songforge.domain.shengyu import (
    SHENGYU_MAX_LYRICS_BYTES,
    is_original_direct_copy_eligible,
    serialize_compact_reference,
    validate_lrc_content,
)
from songforge.domain.workspace import managed_child
from songforge.pipeline.scanner import duration_error, probe_source, sidecar
from songforge.storage.db import Database, digest, verified
from songforge.storage.release import PITCH_FLAGS, publish, published_intact, validate_draft

LYRIC_FLAGS = frozenset(
    (ReviewFlag.LYRICS_MISSING, ReviewFlag.LRCLIB_LOW_CONFIDENCE, ReviewFlag.ASR_LYRICS_UNVERIFIED)
)


def artifact(
    sid,
    rev,
    role,
    path,
    *,
    duration=None,
    source="",
    parents=None,
    model="",
    params=None,
    manual=False,
):
    return ArtifactRecord(
        sid,
        rev,
        role,
        str(path),
        path.stat().st_size,
        digest(path),
        duration,
        source,
        parents or {},
        model,
        params or {},
        manual,
    )


def _usable(item, parents, model="", **params):
    return (
        item is not None
        and item.parent_fingerprints == parents
        and item.model_hash == model
        and all(item.params.get(k) == v for k, v in params.items())
        and verified(item)
    )


def _flags(old, remove, new):
    return tuple(dict.fromkeys([f for f in old if f not in remove] + list(new)))


def _local_text(path, duration):
    if not path:
        return None
    file = Path(path)
    if file.stat().st_size > SHENGYU_MAX_LYRICS_BYTES:
        return None
    try:
        text = file.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    return text if not validate_lrc_content(text, duration) else None


def _lyrics_key(song, local_hash, voice, prior):
    s = song.summary
    parents = {"lrc": local_hash or "", "source": s.input_sha256}
    params = dict(artist=s.artist, title=s.title, album=song.album, recipe="lyrics-v1")
    model = ""
    if prior and prior.source == LyricsSource.LOCAL_ASR:
        parents["vocals"] = voice.sha256
        model = catalog.WHISPER.sha256
        params["runtime_hash"] = catalog.WHISPER_RUNTIME.sha256
    return parents, model, params


class Runner:
    def __init__(
        self,
        db: Database,
        settings: WorkerSettings,
        *,
        check=lambda: None,
        progress=lambda *_: None,
        prepare_model=None,
    ):
        self.db = db
        self.ws = db.workspace
        self.settings = settings
        self.check = check
        self.progress = progress
        self.prepare_model = prepare_model

    def signal(self, stage, percent, message):
        self.check()
        event = (stage, int(percent), message)
        if event != self.last:
            self.last = event
            self.progress(self.task, self.sid, *event)

    def model(self, spec):
        self.check()
        if self.prepare_model is not None:
            return self.prepare_model(spec)
        return catalog.ensure(
            self.ws.models_dir, spec, self.settings, progress=lambda *_: self.check()
        )

    def save(self, stage, *items, **changes):
        with self.db.conn:
            for item in items:
                self.db.put(item)
            self.db.update(self.sid, **changes)
            self.db.checkpoint(self.task, stage)

    def _split_config(self):
        return dict(
            recipe="separation-v1",
            profile=self.settings.separation_profile.value,
            format=self.settings.accompaniment_format.value,
            force_cpu=self.settings.force_cpu,
            preferred_gpu=self.settings.preferred_gpu,
        )

    def _current(self):
        """A completed draft can be skipped only if all upstream identities still match."""
        song = self.db.song(self.sid)
        s = song.summary
        if s.hard_errors or s.draft_status not in {"published", "review"}:
            return False
        if s.draft_status == "review" and self.settings.release_policy == ReleasePolicy.DIRECT_ALL:
            return False
        files = self.db.artifacts(self.sid)
        parents = {"source": s.input_sha256}
        source = Path(s.source_path)
        if self.ws.is_excluded_input_path(source) or digest(source) != s.input_sha256:
            return False
        if not _usable(files.get(R.ORIGINAL), parents, recipe="original-v2"):
            return False
        model = catalog.separation_spec(self.settings.separation_profile)
        for role in (R.VOCALS, R.ACCOMPANIMENT):
            self.check()
            if not _usable(files.get(role), parents, model.sha256, **self._split_config()):
                return False
        voice = files[R.VOCALS]
        lyrics = files.get(R.LYRICS)
        if s.manual_lyrics_locked:
            if not verified(lyrics):
                return False
        else:
            key, model_hash, params = _lyrics_key(song, sidecar(source)[1], voice, lyrics)
            if not _usable(lyrics, key, model_hash, **params):
                return False
        ref = files.get(R.PITCH_REFERENCE)
        if s.manual_pitch_locked:
            if s.pitch_source != PitchSource.OMITTED_BY_USER and not verified(ref):
                return False
        elif not _usable(ref, {"vocals": voice.sha256}, catalog.SWIFT.sha256, recipe="swift-v1"):
            return False
        return s.draft_status == "review" or published_intact(self.db, self.sid)

    def run(self, sid: str, task_id: str | None = None):
        self.sid = sid
        self.last = None
        db = self.db
        # A bulk run (including DIRECT_ALL) never grants approval to a saved edit.
        current = db.song(sid).summary
        if current.manual_draft:
            if task_id:
                with db.conn:
                    db.finish(task_id, "cancelled", "人工草稿须单曲放行")
            return current
        with db.conn:
            self.task = task_id or db.enqueue(sid)
            db.conn.execute("UPDATE tasks SET status='running' WHERE task_id=?", (self.task,))
        try:
            self.signal("verify", 1, "检查已有文件")
            if self._current():
                with db.conn:
                    db.checkpoint(self.task, "verified")
                    db.finish(self.task, "succeeded")
                self.progress(self.task, sid, "done", 100, "已有结果未变化，已跳过")
                return db.song(sid).summary
            with db.conn:
                self.rev = db.fork(sid)
                db.update(
                    sid,
                    draft_status="processing",
                    hard_errors=(),
                    progress_pct=0,
                    status_message_zh="开始处理",
                )
            self.folder = managed_child(self.ws.review_dir, sid, str(self.rev))
            self.folder.mkdir(parents=True)
            self.tools = ffmpeg.discover_tools(self.ws.root)
            original = self._original()
            voice = self._separate(original)
            self._lyrics(voice)
            self._pitch(voice)
            self.signal("validate", 94, "检查发布文件")
            missing = ReviewFlag.LYRICS_MISSING in db.song(sid).summary.review_flags
            _, report = validate_draft(db, sid, allow_missing_lyrics=missing)
            direct = not missing and self.settings.release_policy == ReleasePolicy.DIRECT_ALL
            message = "缺少同步歌词，请校对并补充 LRC" if missing else "需要人工校对"
            self.save(
                "validate",
                draft_status="review" if report.needs_review else "ready",
                progress_pct=100 if report.needs_review and not direct else 96,
                status_message_zh=message if report.needs_review and not direct else "正在发布",
            )
            if not report.needs_review or direct:
                self.signal("publish", 97, "正在整理发布目录")
                publish(db, sid, force=direct, check=self.check)
            with db.conn:
                db.finish(self.task, "succeeded")
            self.progress(self.task, sid, "done", 100, db.song(sid).summary.status_message_zh)
        except CancelledError:
            with db.conn:
                summary = db.song(sid).summary
                reset = {
                    key: "pending"
                    for key in ("separation_state", "lyrics_state", "pitch_state")
                    if getattr(summary, key) == "running"
                }
                db.update(
                    sid, draft_status="pending", status_message_zh="已停止，可随时继续", **reset
                )
                db.finish(self.task, "cancelled")
            raise
        except Exception as exc:
            message = str(exc)[:600] or "处理失败"
            stage = self.last[0] if self.last else ""
            state = {
                "separation": "separation_state",
                "lyrics": "lyrics_state",
                "pitch": "pitch_state",
            }
            with db.conn:
                db.update(
                    sid,
                    draft_status="failed",
                    hard_errors=(message,),
                    status_message_zh=message,
                    **({state[stage]: "failed"} if stage in state else {}),
                )
                db.finish(self.task, "failed", message)
            raise
        return db.song(sid).summary

    def _original(self):
        self.signal("original", 2, "检查原唱文件")
        s = self.db.song(self.sid).summary
        path = Path(s.source_path)
        if self.ws.is_excluded_input_path(path) or digest(path) != s.input_sha256:
            raise ValueError("原始音频文件已变动，请刷新扫描后再处理")
        parents = {"source": s.input_sha256}
        prior = self.db.artifacts(self.sid).get(R.ORIGINAL)
        if _usable(prior, parents, recipe="original-v2"):
            item = prior
        else:
            info = probe_source(path, self.tools)
            if problem := duration_error(info.duration_sec):
                raise ValueError(problem)
            if is_original_direct_copy_eligible(info)[0]:
                dst = self.folder / ("original." + info.extension)
                with path.open("rb") as src, dst.open("xb") as output:
                    shutil.copyfileobj(src, output)
                origin = "copy"
            else:
                dst = self.folder / "original.mp3"
                info = ffmpeg.transcode_audio(path, dst, tools=self.tools)
                origin = "transcode"
            item = artifact(
                self.sid,
                self.rev,
                R.ORIGINAL,
                dst,
                duration=info.duration_sec,
                source=origin,
                parents=parents,
                params={"recipe": "original-v2"},
            )
            if origin == "copy" and item.sha256 != s.input_sha256:
                raise ValueError("复制原唱时输入发生变化")
        self.duration = item.duration_sec
        self.save("original", item, duration_sec=self.duration, separation_state="running")
        return item

    def _separate(self, original):
        self.signal("separation", 6, "准备人声分离")
        from songforge.adapters.separation import separate

        spec = catalog.separation_spec(self.settings.separation_profile)
        params = self._split_config()
        parents = {"source": self.db.song(self.sid).summary.input_sha256}
        prior = self.db.artifacts(self.sid)
        v, a = prior.get(R.VOCALS), prior.get(R.ACCOMPANIMENT)
        if not all(_usable(r, parents, spec.sha256, **params) for r in (v, a)):
            model = self.model(spec)
            ext = (
                ".flac"
                if self.settings.accompaniment_format == AccompanimentFormat.FLAC
                else ".mp3"
            )
            source = Path(self.db.song(self.sid).summary.source_path)
            out = separate(
                source,
                model,
                managed_child(self.ws.vocals_dir, self.sid, f"{self.rev}.flac"),
                self.folder / ("backing" + ext),
                self.settings,
                duration=self.duration,
                tools=self.tools,
                progress=lambda value: self.signal("separation", 8 + value * 55, "分离人声和伴奏"),
            )
            if digest(source) != parents["source"]:
                raise ValueError("分离期间输入文件发生变化")
            params.update(
                backend=out.device.backend,
                device=out.device.name,
                voice_gain=out.voice_gain,
                backing_gain=out.backing_gain,
            )
            v, a = [
                artifact(
                    self.sid,
                    self.rev,
                    role,
                    path,
                    source=spec.model_id,
                    duration=ffmpeg.probe_audio(path, tools=self.tools).duration_sec,
                    parents=parents,
                    model=spec.sha256,
                    params=params,
                )
                for role, path in ((R.VOCALS, out.vocals), (R.ACCOMPANIMENT, out.backing))
            ]
        if (
            abs(a.duration_sec - original.duration_sec)
            > ffmpeg.SHENGYU_MAX_DURATION_DIFF_SEC + 1e-9
        ):
            raise ValueError("原唱与伴奏时长差超过 0.25 秒上限")
        self.save("separation", v, a, separation_state="done")
        return v

    def _lyrics(self, voice):
        self.signal("lyrics", 65, "检查歌词")
        song = self.db.song(self.sid)
        s = song.summary
        prior = self.db.artifacts(self.sid).get(R.LYRICS)
        if s.manual_lyrics_locked:
            if not verified(prior):
                raise ValueError("手动保存的歌词文件已被外部修改，请先校对或恢复")
            self.save("lyrics", prior, lyrics_state="done")
            return
        local, lhash = sidecar(Path(s.source_path))
        parents, model, params = _lyrics_key(song, lhash, voice, prior)
        if _usable(prior, parents, model, **params):
            self.save(
                "lyrics",
                prior,
                lyrics_state="review" if LYRIC_FLAGS.intersection(s.review_flags) else "done",
            )
            return
        parents.pop("vocals", None)
        params.pop("runtime_hash", None)
        model = ""
        text = _local_text(local, self.duration)
        flags = []
        origin = LyricsSource.LOCAL_LRC
        if not text:
            self.signal("lyrics", 68, "正在查询在线歌词")
            meta = SongMetadata(s.artist, s.title, song.album, self.duration)
            try:
                match = lrclib.lookup_lyrics(meta)
            except lrclib.LyricsUnavailable:
                match = None
            self.check()
            if match:
                text = match.synced_lyrics
                origin = LyricsSource.LRCLIB
                params.update(record_id=match.record_id, confidence=match.confidence)
                if match.needs_review:
                    flags.append(ReviewFlag.LRCLIB_LOW_CONFIDENCE)
        if not text:
            from songforge.adapters.asr import transcribe

            self.signal("lyrics", 73, "正在本地识别歌词")
            try:
                result = transcribe(
                    Path(voice.path),
                    self.model(catalog.WHISPER),
                    self.model(catalog.WHISPER_RUNTIME),
                    self.settings,
                    work=self.ws.work_dir,
                    duration=self.duration,
                    check=self.check,
                )
            except (RuntimeError, ValueError, OSError):
                # A failed transcription needs a human lyric, not a stale cached
                # file. Audio and pitch must still pass their normal hard checks.
                self.check()
                with self.db.conn:
                    self.db.discard(self.sid, self.rev, R.LYRICS)
                    self.db.update(
                        self.sid,
                        lrc_path=local,
                        lrc_hash=lhash,
                        lyrics_source=LyricsSource.NONE,
                        lyrics_state="review",
                        review_flags=_flags(
                            s.review_flags, LYRIC_FLAGS, [ReviewFlag.LYRICS_MISSING]
                        ),
                    )
                    self.db.checkpoint(self.task, "lyrics")
                return
            text = result.lyrics
            origin = LyricsSource.LOCAL_ASR
            flags.extend(result.flags)
            model = catalog.WHISPER.sha256
            parents["vocals"] = voice.sha256
            params.update(
                runtime_hash=catalog.WHISPER_RUNTIME.sha256,
                backend=result.device.backend,
                device=result.device.name,
            )
        if issues := validate_lrc_content(text, self.duration):
            raise ValueError(issues[0].message_zh)
        out = self.folder / "lyrics.lrc"
        with out.open("xb") as output:
            output.write(text.encode("utf8"))
        item = artifact(
            self.sid,
            self.rev,
            R.LYRICS,
            out,
            source=origin,
            parents=parents,
            model=model,
            params=params,
        )
        self.save(
            "lyrics",
            item,
            lrc_path=local,
            lrc_hash=lhash,
            lyrics_source=origin,
            lyrics_state="review" if flags else "done",
            review_flags=_flags(s.review_flags, LYRIC_FLAGS, flags),
        )

    def _pitch(self, voice):
        self.signal("pitch", 80, "正在提取旋律参考")
        from songforge.adapters.pitch import extract_pitch

        song = self.db.song(self.sid)
        s = song.summary
        prior = self.db.artifacts(self.sid).get(R.PITCH_REFERENCE)
        if s.manual_pitch_locked:
            if s.pitch_source == PitchSource.OMITTED_BY_USER:
                self.save("pitch", pitch_state="omitted")
            elif verified(prior):
                self.save("pitch", prior, pitch_state="done")
            else:
                raise ValueError("手动保存的旋律参考已被外部修改，请先校对或恢复")
            return
        parents = {"vocals": voice.sha256}
        spec = catalog.SWIFT
        if _usable(prior, parents, spec.sha256, recipe="swift-v1"):
            self.save(
                "pitch",
                prior,
                pitch_state="review" if PITCH_FLAGS.intersection(s.review_flags) else "done",
            )
            return
        result = extract_pitch(
            Path(voice.path),
            self.model(spec),
            progress=lambda value: self.signal("pitch", 80 + value * 12, "正在提取旋律参考"),
        )
        records = []
        if result.notes:
            path = self.folder / "pitch.reference.json"
            with path.open("xb") as output:
                output.write(serialize_compact_reference(result.notes))
            records.append(
                artifact(
                    self.sid,
                    self.rev,
                    R.PITCH_REFERENCE,
                    path,
                    source=PitchSource.AUTO_F0,
                    model=spec.sha256,
                    parents=parents,
                    params={"recipe": "swift-v1"},
                )
            )
        else:
            with self.db.conn:
                self.db.discard(self.sid, self.rev, R.PITCH_REFERENCE)
        self.save(
            "pitch",
            *records,
            pitch_state="review" if result.flags else "done",
            review_flags=_flags(s.review_flags, PITCH_FLAGS, result.flags),
            pitch_source=PitchSource.AUTO_F0 if records else PitchSource.NONE,
            pitch_metrics_json=json.dumps(
                {**asdict(result.metrics), "octave_rate": result.octave_rate}
            ),
        )
