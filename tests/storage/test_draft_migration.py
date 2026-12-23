import sqlite3

from songforge.domain.models import ReviewFlag
from songforge.domain.workspace import PortableWorkspace
from songforge.storage.db import _SCHEMA, Database


def test_old_unreleased_manual_edits_are_held_but_published_revisions_stay_in_history(tmp_path):
    ws = PortableWorkspace(tmp_path)
    ws.ensure_directories()
    old = "\n".join(line for line in _SCHEMA.splitlines() if "manual_draft" not in line)
    conn = sqlite3.connect(ws.db_path)
    try:
        conn.executescript(old)
        with conn:
            conn.executemany(
                """INSERT INTO songs(song_id,source_path,input_sha256,artist,title,album,
                safe_stem,duration_sec,revision,manual_lyrics_locked,draft_status,published_revision)
                VALUES(?,'input.wav',?,'a','b','',?,1,2,1,?,?)""",
                [
                    ("saved", "sha1", "saved", "ready", 1),
                    ("done", "sha2", "done", "published", 2),
                ],
            )
    finally:
        conn.close()
    for _ in range(2):
        db = Database(ws)
        try:
            saved = db.song("saved").summary
            assert saved.manual_draft and saved.draft_status == "review"
            assert saved.review_flags == (ReviewFlag.MANUAL_DRAFT,)
            assert not db.song("done").summary.manual_draft
            assert db.song("done").summary.draft_status == "published"
        finally:
            db.close()
