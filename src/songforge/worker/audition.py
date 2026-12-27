"""One asynchronous, local, read-only audition session per GUI process."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from shutil import rmtree
from threading import Event
from uuid import uuid4

from songforge.adapters import ffmpeg
from songforge.domain import protocol as p
from songforge.domain.models import ArtifactRole
from songforge.domain.workspace import managed_child
from songforge.storage.db import Database


class Audition:
    def __init__(self, workspace, emit):
        self.workspace = workspace
        self.emit = emit
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="audition")
        self.active = None

    def prepare(self, cmd: p.PrepareAuditionCommand, db: Database):
        if not 8000 <= cmd.sample_rate <= 192000:
            raise ValueError("无效的试听采样率")
        if db.song(cmd.song_id).revision != cmd.revision:
            raise ValueError("歌曲已更新，请重新打开校对窗口")
        records = db.artifacts(cmd.song_id, cmd.revision)
        tracks = {
            role.value: Path(records[role].path)
            for role in (ArtifactRole.VOCALS, ArtifactRole.ACCOMPANIMENT, ArtifactRole.ORIGINAL)
            if role in records
        }
        self.close()
        cancelled = Event()
        # The normal startup reconciler also removes abandoned UUID scratch directories.
        folder = managed_child(self.workspace.work_dir, uuid4().hex)
        folder.mkdir()
        self.active = (cmd.request_id, cancelled, folder)
        self.pool.submit(self._decode, cmd, tracks, cancelled, folder)

    def _decode(self, cmd, tracks, cancelled, folder):
        for track, source in tracks.items():
            if cancelled.is_set():
                return
            target = folder / (track + ".pcm")
            try:
                tools = ffmpeg.discover_tools(self.workspace.root)
                ffmpeg.decode_audition(tools, source, target, cmd.sample_rate, cancelled)
            except (OSError, ffmpeg.AudioError):
                if not cancelled.is_set():
                    self.emit(
                        p.ErrorEvent(
                            "audition_failed",
                            "音轨解码失败，请检查文件与磁盘空间",
                            request_id=cmd.request_id,
                        )
                    )
                continue
            if not cancelled.is_set():
                self.emit(p.AuditionReadyEvent(cmd.request_id, track, str(target)))

    def close(self, request_id=None):
        if self.active and (request_id is None or request_id == self.active[0]):
            _, cancelled, folder = self.active
            self.active = None
            cancelled.set()
            self.pool.submit(rmtree, folder, ignore_errors=True)

    def shutdown(self):
        self.close()
        self.pool.shutdown()
