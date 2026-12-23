"""Real UI <-> Real Worker subprocess integration test (no fakes, no mocks)."""

from __future__ import annotations

import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import soundfile as sf
from PySide6.QtWidgets import QApplication

from songforge.domain.models import AccompanimentFormat, ReleasePolicy, SeparationProfile
from songforge.domain.protocol import (
    CheckModelsCommand,
    ErrorEvent,
    ModelStatusEvent,
    ScanInputsCommand,
    SnapshotEvent,
    UpdateSettingsCommand,
    WorkerEvent,
    WorkerSettings,
)
from songforge.domain.workspace import PortableWorkspace
from songforge.ui.main_window import MainWindow
from songforge.ui.worker_client import WorkerProcessClient


def _get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _pump_until(predicate, timeout_sec: float = 15.0) -> bool:
    app = _get_app()
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def test_real_main_window_and_real_worker_subprocess_handshake_scan_and_settings(
    tmp_path: Path,
) -> None:
    _get_app()
    ws = PortableWorkspace(tmp_path)
    ws.ensure_directories()

    # Create a tiny valid WAV inside Input/
    sr = 44100
    t = np.linspace(0.0, 1.0, sr, endpoint=False, dtype=np.float32)
    wave = np.stack([0.2 * np.sin(2 * np.pi * 440.0 * t)] * 2, axis=-1)
    sample = ws.input_dir / "Demo Band - Test Song.wav"
    sf.write(sample, wave, sr, subtype="PCM_16")

    events: list[WorkerEvent] = []
    client = WorkerProcessClient(ws)
    window = MainWindow(ws, on_command=client.send_command, on_close=client.shutdown)
    client.event_received.connect(events.append)
    client.event_received.connect(window.apply_event)

    client.start()
    try:
        # 1. Boot snapshot arrives with default settings & model status
        assert _pump_until(lambda: any(isinstance(e, SnapshotEvent) for e in events))
        assert not any(isinstance(e, ErrorEvent) for e in events)

        # 2. Scan Input/ discovers our WAV without mutating it
        assert client.send_command(
            ScanInputsCommand(request_id="scan-1", paths=[str(ws.input_dir)])
        )
        assert _pump_until(lambda: window.table.rowCount() == 1)
        assert window.table.item(0, 0).text() == "Demo Band - Test Song"
        assert window.lbl_kpi_total.text() == "1"

        # 3. Settings persist through real worker Config/config.json
        new_settings = WorkerSettings(
            separation_profile=SeparationProfile.FAST_GPU,
            accompaniment_format=AccompanimentFormat.FLAC,
            release_policy=ReleasePolicy.DIRECT_ALL,
            proxy_url="http://127.0.0.1:7897",
        )
        assert client.send_command(UpdateSettingsCommand(request_id="cfg-1", settings=new_settings))
        assert _pump_until(lambda: window.settings == new_settings)
        assert ws.config_path.is_file()

        # 4. Model check responds cleanly
        assert client.send_command(CheckModelsCommand(request_id="mdl-1"))
        assert _pump_until(lambda: any(isinstance(e, ModelStatusEvent) for e in events))
        assert not any(isinstance(e, ErrorEvent) for e in events)
    finally:
        window.close()
        assert client.is_running is False


def test_review_real_worker_audition_rejection_and_publish_without_pitch(tmp_path):
    from songforge.domain.models import ArtifactRole as R
    from songforge.domain.models import ReviewFlag
    from songforge.domain.protocol import ReviewSavedEvent
    from songforge.pipeline.runner import artifact
    from songforge.pipeline.scanner import scan_inputs
    from songforge.storage.db import Database

    _get_app()
    ws = PortableWorkspace(tmp_path)
    db = Database(ws)
    try:
        audio = np.zeros(44100)
        sf.write(ws.input_dir / "Band - Local.wav", audio, 44100)
        sid = next(scan_inputs(db, [])).song_id
        with db.conn:
            rev = db.fork(sid)
            for role, root in (
                (R.ORIGINAL, ws.review_dir),
                (R.VOCALS, ws.vocals_dir),
                (R.ACCOMPANIMENT, ws.review_dir),
            ):
                path = root / sid / f"{role.value}.wav"
                path.parent.mkdir(exist_ok=True)
                sf.write(path, audio, 44100)
                db.put(artifact(sid, rev, role, path, duration=1.0))
            db.update(sid, draft_status="review", review_flags=[ReviewFlag.LYRICS_MISSING])
    finally:
        db.close()
    events = []
    client = WorkerProcessClient(ws)
    window = MainWindow(ws, on_command=client.send_command, on_close=client.shutdown)
    client.event_received.connect(events.append)
    client.event_received.connect(window.apply_event)
    client.start()
    try:
        assert _pump_until(lambda: window.table.rowCount() == 1)
        dlg = window.create_review_dialog(sid)
        dlg.show()
        assert _pump_until(lambda: len(dlg._player._stream._buffers) == 3)
        assert all(not buf.flags.writeable for buf in dlg._player._stream._buffers.values())
        dlg.lyrics_editor.setPlainText("[99:59.99]too late")
        dlg.btn_publish.click()
        assert _pump_until(lambda: "时间戳" in dlg.feedback.text())
        assert dlg.isVisible() and dlg.lyrics_editor.toPlainText() == "[99:59.99]too late"
        assert dlg.btn_publish.isEnabled()
        assert not list(ws.output_dir.iterdir())
        dlg.lyrics_editor.setPlainText("[00:00.05]valid")
        dlg.title_edit.setText("Corrected")
        dlg.btn_without_pitch.click()
        assert _pump_until(lambda: any(isinstance(e, ReviewSavedEvent) for e in events))
        assert _pump_until(lambda: not dlg.isVisible() and not list(ws.work_dir.iterdir()))
        suite = ws.batch_dir("B0001") / sid
        lrc = suite / "Band - Corrected.lrc"
        assert lrc.read_bytes() == b"[00:00.05]valid"
        assert len(list(suite.iterdir())) == 3 and not list(suite.glob("*.json"))

        # An external edit invalidates readiness without removing the history entry.
        assert _pump_until(lambda: not window.batch_frame.isHidden())
        lrc.write_bytes(b"external")
        window._trigger_scan_input()
        assert _pump_until(lambda: not window.batch_warning_banner.isHidden())
        assert window.batch_frame.isHidden() and window.lbl_kpi_done.text() == "1"
        assert lrc.read_bytes() == b"external"
        lrc.write_bytes(b"[00:00.05]valid")
        window._trigger_scan_input()
        assert _pump_until(lambda: window.batch_warning_banner.isHidden())
        assert not window.batch_frame.isHidden()
    finally:
        window.close()
