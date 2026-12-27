"""Single SQLite writer. The command reader stays live even while the queue is paused."""

from __future__ import annotations

import logging
from concurrent.futures import CancelledError
from dataclasses import replace
from queue import Queue
from threading import Condition, Event, Thread

from songforge.adapters import catalog, ffmpeg, gpu
from songforge.domain import protocol as p
from songforge.domain.models import ReleasePolicy, ReviewFlag, SongDraftStatus
from songforge.domain.workspace import PortableWorkspace
from songforge.pipeline import review
from songforge.pipeline.runner import Runner
from songforge.pipeline.scanner import scan_inputs
from songforge.storage.db import Database
from songforge.storage.reconcile import reconcile_batches
from songforge.storage.release import delete_song, publish, reconcile_startup
from songforge.storage.settings import load_settings, save_settings
from songforge.worker.audition import Audition
from songforge.worker.diagnostics import export_diagnostics

log = logging.getLogger(__name__)


class Control:
    """Cancellation affects already submitted requests only, including queued songs."""

    def __init__(self):
        self.changed = Condition()
        self.paused = False
        self.ticket = 0
        self.cancelled = {}

    def submit(self):
        with self.changed:
            self.ticket += 1
            return self.ticket

    def pause(self, paused):
        with self.changed:
            self.paused = paused
            self.changed.notify_all()

    def cancel(self, sid=None):
        with self.changed:
            self.cancelled[sid] = self.ticket
            if sid is None:
                self.paused = False
            self.changed.notify_all()

    def check(self, ticket, sid=None):
        with self.changed:
            while True:
                if ticket <= max(self.cancelled.get(None, 0), self.cancelled.get(sid, 0)):
                    raise CancelledError()
                if not self.paused:
                    return
                self.changed.wait()


class Server:
    def __init__(self, ws: PortableWorkspace, emit):
        self.ws = ws
        self.emit = emit
        self.control = Control()
        self.jobs = Queue()
        self.ready = Event()
        self.started = False
        self.gpus: tuple[p.GpuOption, ...] = ()
        self.audition = Audition(ws, emit)

    def snapshot(self, db, active=None):
        songs = db.songs()
        queue = [s for s in songs if s.draft_status != SongDraftStatus.PUBLISHED]
        total = sum(s.progress_pct for s in queue) // max(len(queue), 1)
        self.emit(
            p.SnapshotEvent(
                songs,
                db.batches(),
                active,
                total,
                self.models,
                self.settings,
                gpus=self.gpus,
                batch_warnings=db.batch_warnings,
            )
        )

    def error(self, cmd, exc, code="command_failed"):
        log.exception("Worker %s", code)
        self.emit(
            p.ErrorEvent(
                code, str(exc)[:600] or "操作失败", request_id=getattr(cmd, "request_id", None)
            )
        )

    def serve(self, stream):
        thread = Thread(target=self._worker, name="songforge-writer")
        thread.start()
        self.ready.wait()
        if not self.started:
            thread.join()
            return 1
        try:
            for line in stream:
                cmd = None
                try:
                    cmd = p.deserialize_command(line.decode("utf8"))
                    if isinstance(cmd, p.ShutdownCommand):
                        self.control.cancel()
                        break
                    self._submit(cmd)
                except Exception as exc:
                    self.error(cmd, exc, "protocol_error" if cmd is None else "command_failed")
        finally:
            self.control.pause(False)
            self.audition.shutdown()
            self.jobs.put(None)
            thread.join()
        return 0

    def _submit(self, cmd):
        if isinstance(cmd, (p.PauseCommand, p.ResumeCommand)):
            pause = isinstance(cmd, p.PauseCommand)
            self.control.pause(pause)
            self.emit(p.LogEvent("info", "已请求暂停" if pause else "继续处理"))
        elif isinstance(cmd, p.CancelCommand):
            self.control.cancel(cmd.song_id)
            self.emit(p.LogEvent("info", "已请求取消", cmd.song_id))
        elif isinstance(cmd, p.CloseAuditionCommand):
            self.audition.close(cmd.request_id)
        elif isinstance(cmd, (p.GetReviewDetailCommand, p.PrepareAuditionCommand)):
            reader = Database(self.ws, readonly=True)
            try:
                if isinstance(cmd, p.GetReviewDetailCommand):
                    self.emit(review.detail(reader, cmd.song_id, cmd.request_id))
                else:
                    self.audition.prepare(cmd, reader)
            finally:
                reader.close()
        else:
            self.jobs.put((self.control.submit(), cmd))

    def _worker(self):
        db = None
        try:

            def probe(path):
                return ffmpeg.probe_audio(path, tools=ffmpeg.discover_tools(self.ws.root))

            db = Database(self.ws, probe_audio=probe)
            reconcile_startup(db)
            try:
                self.gpus = tuple(
                    p.GpuOption(card.name, card.dedicated_bytes, gpu.is_discrete_gpu(card))
                    for card in gpu.list_selectable_gpus()
                )
            except Exception:
                log.warning("无法读取显卡列表，仍可使用 CPU", exc_info=True)
            warning = None
            try:
                self.settings = load_settings(self.ws.config_path)
            except (OSError, ValueError, TypeError):
                self.settings = p.WorkerSettings()
                warning = "配置文件格式异常，已暂时使用默认设置（原文件未改动）"
            self.models = catalog.status(self.ws.models_dir)
            self.snapshot(db)
            if warning:
                self.emit(p.LogEvent("warning", warning))
            self.started = True
            self.ready.set()
            while (job := self.jobs.get()) is not None:
                ticket, cmd = job
                try:
                    self._execute(db, ticket, cmd)
                except CancelledError:
                    if isinstance(cmd, (p.SaveReviewCommand, p.ResearchLyricsCommand)):
                        self.emit(
                            p.ErrorEvent("cancelled", "操作已取消", request_id=cmd.request_id)
                        )
                    else:
                        self.emit(p.LogEvent("info", "任务已取消"))
                except Exception as exc:
                    self.error(cmd, exc)
                self.snapshot(db)
        except Exception as exc:
            self.error(None, exc, "worker_failed")
        finally:
            if db is not None:
                db.close()
            self.ready.set()

    def _execute(self, db, ticket, cmd):
        def check():
            self.control.check(ticket, getattr(cmd, "song_id", None))

        check()
        # Scan and select in one queued job. This includes drops already submitted
        # and songs added to Input after startup, without racing an old UI snapshot.
        if isinstance(cmd, p.ScanInputsCommand) or (
            isinstance(cmd, p.StartBatchCommand) and cmd.song_ids is None
        ):
            reconcile_batches(db)
            for song in scan_inputs(
                db,
                cmd.paths if isinstance(cmd, p.ScanInputsCommand) else [],
                check=check,
                on_error=lambda msg: self.emit(
                    p.ErrorEvent("scan_failed", msg, request_id=cmd.request_id)
                ),
            ):
                # Unchanged history is already present in the next snapshot.
                if song.draft_status != SongDraftStatus.PUBLISHED:
                    self.emit(p.SongUpdatedEvent(song))
            if isinstance(cmd, p.ScanInputsCommand):
                return
        if isinstance(cmd, (p.StartBatchCommand, p.RetryFailedCommand)):
            self._batch(db, ticket, cmd)
            self._models()
        elif isinstance(cmd, p.DeleteSongCommand):
            name = delete_song(db, cmd.song_id)
            self.emit(p.LogEvent("info", f"已删除失败记录：{name}", cmd.song_id))
        elif isinstance(cmd, p.UpdateSettingsCommand):
            save_settings(self.ws.config_path, cmd.settings)
            self.settings = cmd.settings
        elif isinstance(cmd, p.ExportDiagnosticsCommand):
            report = export_diagnostics(db)
            self.emit(
                p.DiagnosticsExportedEvent(
                    cmd.request_id, str(report), "诊断报告已保存到 Logs 目录"
                )
            )
        elif isinstance(cmd, (p.CheckModelsCommand, p.DownloadModelCommand)):
            if isinstance(cmd, p.DownloadModelCommand):
                if cmd.model_id not in catalog.CATALOG:
                    raise ValueError("未知模型")
                self._prepare_model(catalog.CATALOG[cmd.model_id], cmd.request_id, check, cmd)
            self._models()
        elif isinstance(cmd, p.ResearchLyricsCommand):
            self.emit(review.research_lyrics(db, cmd, check=check))
        elif isinstance(cmd, (p.SaveReviewCommand, p.ForceExportCommand)):
            if isinstance(cmd, p.SaveReviewCommand):
                before = db.song(cmd.song_id).revision
                try:
                    review.save_review(db, cmd, check=check)
                except Exception as exc:
                    # A release can fail after the edit itself is durable. Allow
                    # this dialog to retry that revision, never someone else's.
                    after = db.song(cmd.song_id).revision
                    if after == before:
                        raise
                    reason = "已取消" if isinstance(exc, CancelledError) else str(exc)[:500]
                    self.emit(
                        p.ErrorEvent(
                            "release_failed",
                            f"草稿已保存，发布失败。{reason}",
                            request_id=cmd.request_id,
                            saved_revision=after,
                        )
                    )
                    return
                self.emit(p.ReviewSavedEvent(cmd.request_id, cmd.song_id))
            else:
                publish(db, cmd.song_id, force=True, check=check)
            self.emit(p.SongUpdatedEvent(db.song(cmd.song_id).summary))
            self.emit(p.BatchUpdatedEvent(db.batches()))
        else:
            raise ValueError("未知操作")

    def _models(self):
        self.models = catalog.status(self.ws.models_dir)
        self.emit(p.ModelStatusEvent(self.models))

    def _prepare_model(self, spec, request_id, check, cmd: p.DownloadModelCommand | None = None):
        """Share transfer reporting between manual downloads and on-demand acquisition."""
        last = -1

        def notify(pct):
            nonlocal last
            if pct > last:
                last = pct
                self.emit(
                    p.ModelProgressEvent(
                        request_id,
                        spec.model_id,
                        pct,
                        f"正在准备模型 {spec.model_id} ({pct}%)",
                    )
                )

        def progress(done, total):
            check()
            if last < 0:
                notify(0)
            # Transfers can restart from zero on another mirror. Reserve 100 for
            # a verified, atomically installed model, even after the last byte.
            notify(min(95, (done * 20 // total) * 5))

        if cmd is not None:
            notify(0)
        path = catalog.ensure(
            self.ws.models_dir,
            spec,
            self.settings,
            source=cmd.source if cmd else "auto",
            local_path=cmd.local_path if cmd else None,
            proxy_url=cmd.proxy_url if cmd else None,
            progress=progress,
        )
        if last >= 0:  # A cache hit during processing does not start a transfer.
            notify(100)
        return path

    def _batch(self, db, ticket, cmd):
        settings = self.settings
        retry = isinstance(cmd, p.RetryFailedCommand)
        if not retry:
            settings = replace(
                settings,
                separation_profile=cmd.separation_profile,
                accompaniment_format=cmd.accompaniment_format,
                release_policy=cmd.release_policy,
            )
        songs = {s.song_id: s for s in db.songs()}
        if cmd.song_ids is None:
            ids = {
                sid: song
                for sid, song in songs.items()
                if song.draft_status != SongDraftStatus.PUBLISHED
                and (retry or song.draft_status != SongDraftStatus.FAILED)
                and (
                    song.draft_status != SongDraftStatus.REVIEW
                    or settings.release_policy == ReleasePolicy.DIRECT_ALL
                    or ReviewFlag.LYRICS_MISSING in song.review_flags
                )
            }
        else:
            ids = dict.fromkeys(cmd.song_ids)
        if ids.keys() - songs.keys():
            raise ValueError("未找到指定歌曲")
        with db.conn:
            tasks = [
                (sid, db.enqueue(sid))
                for sid in ids
                if not songs[sid].manual_draft
                and (not retry or songs[sid].draft_status == SongDraftStatus.FAILED)
            ]
        # Task progress carries its own ID. Repeating the entire library for every
        # song makes the JSONL stream grow quadratically with the size of a queue.
        started = False
        batches = db.batches()
        warnings = db.batch_warnings
        for sid, task in tasks:

            def check(current=sid):
                self.control.check(ticket, current)

            def progress(tid, song_id, stage, value, message):
                self.emit(p.TaskProgressEvent(tid, song_id, stage, value, message))

            def prepare_model(spec, check=check):
                return self._prepare_model(spec, cmd.request_id, check)

            try:
                check()
                if not started:
                    self.snapshot(db, task)
                    started = True
                Runner(
                    db, settings, check=check, progress=progress, prepare_model=prepare_model
                ).run(sid, task)
            except CancelledError:
                with db.conn:
                    db.finish(task, "cancelled")
            except Exception as exc:
                with db.conn:
                    db.finish(task, "failed", str(exc)[:600])
                self.error(cmd, exc, "processing_failed")
            self.emit(p.SongUpdatedEvent(db.song(sid).summary))
            current = db.batches()
            if db.batch_warnings != warnings:
                warnings = db.batch_warnings
                self.snapshot(db, task)
            elif current != batches:
                self.emit(p.BatchUpdatedEvent(current))
            batches = current
