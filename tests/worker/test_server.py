"""Exercise a real long-lived process with an open stdin, including native imports."""

import os
import subprocess
import sys
import threading
from pathlib import Path
from queue import Queue

import numpy as np
import soundfile as sf

from songforge.domain import protocol as p
from songforge.domain.models import SeparationProfile
from songforge.worker.server import Control


def test_targeted_cancel_does_not_poison_future_work():
    from concurrent.futures import CancelledError

    import pytest

    ctl = Control()
    job = ctl.submit()
    ctl.cancel("one")
    with pytest.raises(CancelledError):
        ctl.check(job, "one")
    ctl.check(job, "two")
    ctl.check(ctl.submit(), "one")


def test_worker_real_ipc_live_controls_and_settings(tmp_path):
    root = tmp_path / "目录 with spaces"
    offline = tmp_path / "offline"
    offline.mkdir()
    # Reject before inference or network. Reaches NumPy import while stdin is idle.
    (offline / "mdx.onnx").write_bytes(b"broken")
    (offline / "mel-roformer.fp16.onnx").write_bytes(b"broken")
    src = Path(__file__).resolve().parents[2] / "src"
    env = {**os.environ, "SONGFORGE_OFFLINE_MODELS_DIR": str(offline), "PYTHONPATH": str(src)}
    cmd = [sys.executable, "-m", "songforge.worker", "--root", str(root)]
    proc = subprocess.Popen(
        cmd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    )
    lines = Queue()

    def drain():
        for raw in proc.stdout:
            lines.put(raw)
        lines.put(None)

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()

    def send(message):
        proc.stdin.write((p.serialize_message(message) + "\n").encode())
        proc.stdin.flush()

    def until(kind):
        while True:
            raw = lines.get(timeout=20)
            assert raw and raw.endswith(b"\n") and raw.startswith(b"{")
            event = p.deserialize_event(raw.decode("utf8"))
            if event.type == kind:
                return event
            assert event.type != "error", event

    try:
        first = until("snapshot")
        assert not first.songs and len(first.models) == 5
        proc.stdin.write(b"not-json\n")
        proc.stdin.flush()
        assert until("error").code == "protocol_error"
        cfg = p.WorkerSettings(force_cpu=True, preferred_gpu="中文设置")
        send(p.UpdateSettingsCommand("config", cfg))
        assert until("snapshot").settings == cfg
        send(p.CheckModelsCommand("models"))
        assert not any(m.verified_sha256 for m in until("model_status").models)
        until("snapshot")
        send(p.DownloadModelCommand("dl", "swift-f0-0.3.0", "local", str(offline)))
        assert until("error").request_id == "dl"
        until("snapshot")
        sf.write(root / "Input" / "测试 - Demo.wav", np.zeros(44100), 44100)
        send(p.ScanInputsCommand("scan", []))
        song = until("snapshot").songs[0]
        sid = song.song_id
        send(p.PauseCommand("pause"))
        send(p.StartBatchCommand("queued"))
        send(p.GetReviewDetailCommand("read", sid))
        assert until("review_detail").request_id == "read"
        send(p.CancelCommand("cancel"))
        assert until("snapshot").songs[0].draft_status == "pending"
        send(p.ResumeCommand("resume"))
        send(p.StartBatchCommand("start", [sid], SeparationProfile.FAST_GPU))
        assert until("task_progress").song_id == sid
        assert until("error").request_id == "start"
        assert until("snapshot").songs[0].draft_status == "failed"
        send(p.RetryFailedCommand("retry"))
        assert until("error").request_id == "retry"
        until("snapshot")
        for message in [
            p.ForceExportCommand("force", sid),
            p.SaveReviewCommand("save", sid),
            p.ResearchLyricsCommand("research", sid, "a", "b"),
        ]:
            send(message)
            assert until("error").request_id == message.request_id
            until("snapshot")
        assert not list((root / "Output").rglob("*"))
        send(p.DeleteSongCommand("del", sid))
        assert until("snapshot").songs == ()
        assert (root / "Input" / "测试 - Demo.wav").is_file()
        send(p.ShutdownCommand("stop"))
        assert proc.wait(timeout=10) == 0
        assert lines.get(timeout=5) is None
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=10)
        reader.join(timeout=5)
        proc.stdin.close()
        proc.stdout.close()
    restart = subprocess.run(cmd, env=env, input=b"", capture_output=True, check=True, timeout=20)
    snap = p.deserialize_event(restart.stdout.decode("utf8"))
    assert snap.settings == cfg and snap.songs == ()


def test_native_and_python_stdout_are_quarantined(tmp_path):
    script = """
from songforge.worker import server
import os
original=server.Server._execute
def noise(self,*args):
    print("python-noise")
    os.write(1,b"native-noise")
    original(self,*args)
server.Server._execute=noise
from songforge.worker.__main__ import main
raise SystemExit(main())
"""
    env = {
        **os.environ,
        "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src"),
        "SONGFORGE_OFFLINE_MODELS_DIR": "",
    }
    data = (p.serialize_message(p.CheckModelsCommand("test")) + "\n").encode()
    run = subprocess.run(
        [sys.executable, "-c", script, "--root", str(tmp_path)],
        input=data,
        env=env,
        capture_output=True,
        timeout=20,
        check=True,
    )
    events = [p.deserialize_event(line.decode()) for line in run.stdout.splitlines()]
    assert [e.type for e in events] == ["snapshot", "model_status", "snapshot"]
    log = (tmp_path / "Logs" / "worker.log").read_bytes()
    assert b"python-noise" in log and b"native-noise" in log
