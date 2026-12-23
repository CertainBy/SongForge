"""One writer connection per workspace; callers own transaction scopes."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from uuid import uuid4

from songforge.domain.batching import BatchSlot
from songforge.domain.models import (
    ArtifactRecord,
    ArtifactRole,
    AudioProbeInfo,
    BatchSummary,
    LyricsSource,
    PitchSource,
    ReviewFlag,
    SongDraftStatus,
    SongSummary,
)
from songforge.domain.workspace import PortableWorkspace

_SCHEMA = """
CREATE TABLE IF NOT EXISTS songs (
 song_id TEXT PRIMARY KEY, source_path TEXT NOT NULL, input_sha256 TEXT NOT NULL UNIQUE,
 artist TEXT NOT NULL, title TEXT NOT NULL, album TEXT NOT NULL,
 safe_stem TEXT NOT NULL UNIQUE COLLATE NOCASE,
 duration_sec REAL NOT NULL, lrc_path TEXT, lrc_hash TEXT, revision INTEGER NOT NULL DEFAULT 0,
 draft_status TEXT NOT NULL DEFAULT 'pending', published_revision INTEGER, published_batch_id TEXT,
 published_original_sha256 TEXT, review_flags TEXT NOT NULL DEFAULT '[]',
 hard_errors TEXT NOT NULL DEFAULT '[]',
 manual_lyrics_locked INTEGER NOT NULL DEFAULT 0, manual_pitch_locked INTEGER NOT NULL DEFAULT 0,
 manual_draft INTEGER NOT NULL DEFAULT 0, draft_pitch_action TEXT NOT NULL DEFAULT 'unchanged',
 forced_publish INTEGER NOT NULL DEFAULT 0, pitch_metrics_json TEXT,
 separation_state TEXT NOT NULL DEFAULT 'pending',lyrics_state TEXT NOT NULL DEFAULT 'pending',
 pitch_state TEXT NOT NULL DEFAULT 'pending', lyrics_source TEXT NOT NULL DEFAULT 'none',
 pitch_source TEXT NOT NULL DEFAULT 'none', progress_pct INTEGER NOT NULL DEFAULT 0,
 status_message_zh TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS artifacts (
 song_id TEXT NOT NULL REFERENCES songs(song_id), revision INTEGER NOT NULL, role TEXT NOT NULL,
 path TEXT NOT NULL, size_bytes INTEGER NOT NULL, sha256 TEXT NOT NULL,
 duration_sec REAL,source TEXT NOT NULL,
 parent_fingerprints TEXT NOT NULL,model_hash TEXT NOT NULL,params TEXT NOT NULL,
 manual_locked INTEGER NOT NULL,
 PRIMARY KEY(song_id,revision,role)
);
CREATE TABLE IF NOT EXISTS tasks (
 task_id TEXT PRIMARY KEY,song_id TEXT NOT NULL REFERENCES songs(song_id),
 status TEXT NOT NULL CHECK(status IN ('queued','running','succeeded','failed','cancelled')),
 last_verified_stage TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, finished_at TEXT
);
CREATE TABLE IF NOT EXISTS batches (
 batch_id TEXT NOT NULL,song_id TEXT PRIMARY KEY REFERENCES songs(song_id),
 stem TEXT NOT NULL, size_bytes INTEGER NOT NULL, hashes TEXT NOT NULL, UNIQUE(batch_id,stem)
);
CREATE TABLE IF NOT EXISTS release_journal (
 release_id TEXT PRIMARY KEY,song_id TEXT NOT NULL REFERENCES songs(song_id),
 revision INTEGER NOT NULL,
 old_path TEXT,new_path TEXT NOT NULL,archive TEXT NOT NULL,hashes TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('prepared','committed','rolled_back')),
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


def digest(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def verified(record: ArtifactRecord | None) -> bool:
    if record is None:
        return False
    path = Path(record.path)
    try:
        return (
            not path.is_symlink()
            and path.is_file()
            and path.stat().st_size == record.size_bytes
            and digest(path) == record.sha256
        )
    except OSError:
        return False


@dataclass(frozen=True, slots=True)
class Song:
    summary: SongSummary
    revision: int
    safe_stem: str
    duration_sec: float
    album: str
    lrc_path: str | None
    lrc_hash: str | None
    pitch_metrics_json: str | None


def _song(row):
    values = {k: row[k] for k in row.keys()}
    values["display_name"] = row["safe_stem"]
    for key, enum in (
        ("draft_status", SongDraftStatus),
        ("lyrics_source", LyricsSource),
        ("pitch_source", PitchSource),
    ):
        values[key] = enum(row[key])
    for key in ("manual_lyrics_locked", "manual_pitch_locked", "forced_publish", "manual_draft"):
        values[key] = bool(row[key])
    values["review_flags"] = tuple(ReviewFlag(f) for f in json.loads(row["review_flags"]))
    values["hard_errors"] = tuple(json.loads(row["hard_errors"]))
    summary = SongSummary(**{f.name: values[f.name] for f in fields(SongSummary)})
    return Song(summary, **{f.name: values[f.name] for f in fields(Song) if f.name != "summary"})


def _unconfigured_probe(path: Path) -> AudioProbeInfo:
    raise RuntimeError("发布前必须配置音频校验服务")


class Database:
    def __init__(
        self,
        workspace: PortableWorkspace,
        *,
        readonly: bool = False,
        probe_audio: Callable[[Path], AudioProbeInfo] = _unconfigured_probe,
    ):
        self.workspace = workspace
        self.probe_audio = probe_audio
        self.batch_warnings: tuple[str, ...] = ()
        self.unavailable_batches: frozenset[str] = frozenset()
        path = workspace.db_path
        if not readonly:
            workspace.ensure_directories()
        self.conn = sqlite3.connect(
            path.absolute().as_uri() + "?mode=ro" if readonly else path, uri=readonly, timeout=10
        )
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        if not readonly:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=FULL")
            self.conn.executescript(_SCHEMA)
            self._migrate_drafts()
        self.columns = {r[1] for r in self.conn.execute("PRAGMA table_info(songs)")}

    def _migrate_drafts(self):
        """Old 'save draft' cleared review flags. Preserve unpublished manual edits."""
        columns = {r[1] for r in self.conn.execute("PRAGMA table_info(songs)")}
        if "manual_draft" in columns:
            return
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            self.conn.execute("ALTER TABLE songs ADD manual_draft INTEGER NOT NULL DEFAULT 0")
            self.conn.execute(
                "ALTER TABLE songs ADD draft_pitch_action TEXT NOT NULL DEFAULT 'unchanged'"
            )
            self.conn.execute("""
                UPDATE songs SET manual_draft=1, draft_status='review',
                    review_flags=json_insert(review_flags, '$[#]', 'manual_draft'),
                    status_message_zh='已保留人工草稿，请单曲确认发布'
                WHERE draft_status IN ('ready','review')
                AND (manual_lyrics_locked OR manual_pitch_locked)
                AND (published_revision IS NULL OR revision > published_revision)
            """)

    def close(self):
        self.conn.close()

    def song(self, sid: str) -> Song:
        row = self.conn.execute("SELECT * FROM songs WHERE song_id=?", (sid,)).fetchone()
        if row is None:
            raise KeyError("歌曲不存在，请重新扫描")
        return _song(row)

    def songs(self) -> tuple[SongSummary, ...]:
        return tuple(
            _song(r).summary for r in self.conn.execute("SELECT * FROM songs ORDER BY rowid")
        )

    def stems(self, exclude=""):
        names = {
            r[0]
            for r in self.conn.execute(
                "SELECT safe_stem FROM songs WHERE song_id<>? "
                "UNION SELECT song_id FROM songs WHERE song_id<>? "
                "UNION SELECT stem FROM batches WHERE song_id<>?",
                (exclude, exclude, exclude),
            )
        }
        return names

    def update(self, sid: str, **changes):
        if not changes or changes.keys() - self.columns:
            raise ValueError("未知歌曲字段")
        for key in ("review_flags", "hard_errors"):
            if key in changes:
                changes[key] = json.dumps(changes[key], ensure_ascii=False)
        assignments = ",".join(f"{k}=?" for k in changes)
        self.conn.execute(
            f"UPDATE songs SET {assignments} WHERE song_id=?", (*changes.values(), sid)
        )

    def fork(self, sid: str) -> int:
        """Copy references, never bytes. Immutable files survive a draft change."""
        rev = self.song(sid).revision + 1
        self.conn.execute(
            """INSERT INTO artifacts SELECT song_id,?,role,path,size_bytes,sha256,
        duration_sec,source,parent_fingerprints,model_hash,params,manual_locked
        FROM artifacts WHERE song_id=? AND revision=?""",
            (rev, sid, rev - 1),
        )
        self.update(sid, revision=rev)
        return rev

    def put(self, record: ArtifactRecord):
        d = asdict(record)
        if record.role != ArtifactRole.SOURCE:
            d["path"] = str(
                Path(record.path).absolute().relative_to(self.workspace.root.absolute())
            )
        for k in ("params", "parent_fingerprints"):
            d[k] = json.dumps(d[k], ensure_ascii=False, allow_nan=False)
        self.conn.execute(
            """INSERT OR REPLACE INTO artifacts VALUES(
            :song_id,:revision,:role,:path,:size_bytes,:sha256,:duration_sec,:source,
            :parent_fingerprints,:model_hash,:params,:manual_locked)""",
            d,
        )

    def discard(self, sid: str, rev: int, role: ArtifactRole):
        self.conn.execute(
            "DELETE FROM artifacts WHERE song_id=? AND revision=? AND role=?", (sid, rev, role)
        )

    def artifacts(self, sid: str, rev: int | None = None) -> dict[ArtifactRole, ArtifactRecord]:
        if rev is None:
            rev = self.song(sid).revision
        items = {}
        for row in self.conn.execute(
            "SELECT * FROM artifacts WHERE song_id=? AND revision=?", (sid, rev)
        ):
            d = dict(row)
            d["role"] = role = ArtifactRole(d["role"])
            if role != ArtifactRole.SOURCE:
                d["path"] = str(self.workspace.root / d["path"])
            d["manual_locked"] = bool(d["manual_locked"])
            for k in ("params", "parent_fingerprints"):
                d[k] = json.loads(d[k])
            items[role] = ArtifactRecord(**d)
        return items

    def enqueue(self, sid: str) -> str:
        task = uuid4().hex
        self.conn.execute(
            "INSERT INTO tasks(task_id,song_id,status) VALUES(?,?,'queued')", (task, sid)
        )
        return task

    def checkpoint(self, task: str, stage: str):
        self.conn.execute("UPDATE tasks SET last_verified_stage=? WHERE task_id=?", (stage, task))

    def finish(self, task: str, status: str, error=""):
        self.conn.execute(
            "UPDATE tasks SET status=?,error=?,finished_at=CURRENT_TIMESTAMP WHERE task_id=?",
            (status, error, task),
        )

    def slots(self) -> list[BatchSlot]:
        groups = {}
        for batch, sid, size in self.conn.execute(
            "SELECT batch_id,song_id,size_bytes FROM batches ORDER BY batch_id"
        ):
            groups.setdefault(batch, {})[sid] = size
        return [BatchSlot(k, v) for k, v in groups.items()]

    def batches(self) -> tuple[BatchSummary, ...]:
        """Ready-to-import batches. All history remains accessible via songs() and slots()."""
        return tuple(
            BatchSummary(
                slot.batch_id,
                str(self.workspace.batch_dir(slot.batch_id)),
                slot.song_count,
                slot.total_bytes,
                tuple(slot.songs),
            )
            for slot in self.slots()
            if slot.batch_id not in self.unavailable_batches
        )
