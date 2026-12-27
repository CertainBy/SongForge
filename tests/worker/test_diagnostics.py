import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from songforge import __version__
from songforge.adapters import catalog, ffmpeg, gpu
from songforge.domain import protocol as p
from songforge.domain.workspace import PortableWorkspace
from songforge.storage.db import Database
from songforge.worker import diagnostics


def test_real_worker_dispatch_exports_only_allowlisted_data(tmp_path):
    root = tmp_path / "用户资料 甲"
    ws = PortableWorkspace(root)
    db = Database(ws)
    secret = r"E:\音乐\个人收藏 私密\某歌手 - 某首音乐.mp3"
    lyric = "私人歌词不应出现在诊断中"
    try:
        with db.conn:
            db.conn.execute(
                """INSERT INTO songs(
                    song_id,source_path,input_sha256,artist,title,album,safe_stem,
                    duration_sec,draft_status,hard_errors)
                    VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (
                    "隐私编号",
                    secret,
                    "a" * 64,
                    "某歌手",
                    "某首音乐",
                    "某专辑",
                    "私密文件名",
                    120.0,
                    "failed",
                    '["' + lyric + '"]',
                ),
            )
            db.conn.execute(
                "INSERT INTO batches VALUES(?,?,?,?,?)",
                ("B0001", "隐私编号", "私密文件名", 123456, "{}"),
            )
    finally:
        db.close()
    private_data = [
        "2026-09-01 08:02:03,000 ERROR Worker processing_failed",
        f"AudioError: {secret}",
        r'  File "C:\Users\绝密姓名\私密代码.py", line 27, in something',
        r"\\网络共享\语音\private.flac",
        "Authorization: Bearer abcTOKEN",
        "2026-09-01 08:02:04,123 INFO [00:00.05]" + lyric,
        lyric,
        "2026-09-01 08:02:05,123 WARNING " + lyric,
        "Whisper vulkan child exit 1: /home/guest/lyrics.lrc",
        "RIFF_audio_raw_bytes",
    ]
    logs = ["2010-01-02 01:02:03,004 INFO historical"] * 15
    logs += ["2026-09-01 08:00:00,123 INFO hello"] * (200 - len(private_data))
    logs += private_data
    original = ("\r\n".join(logs) + "\r\n").encode()
    (ws.logs_dir / "worker.log").write_bytes(original)
    env = {
        **os.environ,
        "SONGFORGE_OFFLINE_MODELS_DIR": "",
        "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src"),
    }
    cmd = p.ExportDiagnosticsCommand("诊断-01")
    proc = subprocess.run(
        [sys.executable, "-m", "songforge.app", "--worker", "--root", str(root)],
        input=(p.serialize_message(cmd) + "\n").encode(),
        env=env,
        capture_output=True,
        timeout=30,
        check=True,
    )
    events = [p.deserialize_event(line.decode("utf8")) for line in proc.stdout.splitlines()]
    assert [e.type for e in events] == ["snapshot", "diagnostics_exported", "snapshot"]
    evt = events[1]
    assert evt.request_id == cmd.request_id and evt.message_zh
    path = Path(evt.file_path)
    assert path.parent == ws.logs_dir
    assert re.fullmatch(r"diagnostics-[0-9]{8}-[0-9]{6}\.txt", path.name)
    report = path.read_text(encoding="utf8")
    for token in (
        __version__,
        "Python",
        "OS ",
        "frozen=False",
        "DXGI",
        "DirectML",
        "Vulkan",
        "FFmpeg",
        "SHA-256",
        "failed=1",
        "B0001",
        "123456",
        "Worker processing_failed",
        "L27",
        "Whisper vulkan child exit 1",
        *catalog.CATALOG,
    ):
        assert token in report
    for private in (
        secret,
        lyric,
        "某歌手",
        "某首音乐",
        "某专辑",
        "私密",
        "某首音乐.mp3",
        "abcTOKEN",
        "网络共享",
        "private.flac",
        "绝密姓名",
        "用户资料 甲",
        "/home/guest",
        "RIFF_audio",
        "隐私编号",
        "2010-01-02",
        "[00:00.05]",
        "a" * 64,
    ):
        assert private not in report
    tail = report.split("[worker.log", 1)[1].splitlines()[1:]
    assert len(tail) == 200 and tail[0].startswith("2026-09-01")
    assert (ws.logs_dir / "worker.log").read_bytes().startswith(original)


def test_tail_handles_multiblock_line_invalid_utf8_and_no_final_newline(tmp_path):
    log = tmp_path / "worker.log"
    assert not diagnostics._recent_logs(log)
    log.write_bytes(b"INFO x\nWARNING " + b"\xff" * 150000 + b"\nRuntimeError: secret")
    assert diagnostics._recent_logs(log, 2) == ["WARNING [已脱敏]", "RuntimeError [已脱敏]"]


def test_diagnostic_tolerates_missing_tools_and_does_not_copy_probe_errors(tmp_path, monkeypatch):
    def failing(*a):
        raise ffmpeg.AudioError("private name")

    monkeypatch.setattr(ffmpeg, "discover_tools", failing)
    monkeypatch.setattr(gpu, "enumerate_devices", failing)
    monkeypatch.delenv("SONGFORGE_OFFLINE_MODELS_DIR", raising=False)
    db = Database(PortableWorkspace(tmp_path))
    try:
        first = diagnostics.export_diagnostics(db)
        second = diagnostics.export_diagnostics(db)
        assert first != second
        report = first.read_text(encoding="utf8")
        assert "未找到" in report and "枚举失败" in report and "private name" not in report
    finally:
        db.close()


def test_export_diagnostics_rejects_logs_directory_link(tmp_path, directory_link):
    ws = PortableWorkspace(tmp_path)
    db = Database(ws)
    try:
        ws.logs_dir.rmdir()
        directory_link(ws.logs_dir, ws.input_dir)
        with pytest.raises(ValueError, match="联接|链接"):
            diagnostics.export_diagnostics(db)
        assert list(ws.input_dir.iterdir()) == []
    finally:
        db.close()
