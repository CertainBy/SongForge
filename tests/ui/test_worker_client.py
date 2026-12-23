"""Real QProcess JSONL bridge tests using a tiny fake worker script."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from songforge.domain.protocol import (
    ErrorEvent,
    LogEvent,
    PauseCommand,
    SnapshotEvent,
    WorkerEvent,
)
from songforge.domain.workspace import PortableWorkspace
from songforge.ui.worker_client import WorkerProcessClient

_FAKE_WORKER = """
import json, sys
from songforge.domain.protocol import (
    LogEvent,
    SnapshotEvent,
    deserialize_command,
    serialize_message,
)

sys.stdout.write(serialize_message(SnapshotEvent(songs=(), batches=())) + "\\n")
sys.stdout.flush()

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    cmd = deserialize_command(line)
    if cmd.type == "pause":
        sys.stdout.write(serialize_message(LogEvent(level="info", message_zh="已暂停")) + "\\n")
        sys.stdout.flush()
    elif cmd.type == "shutdown":
        sys.stdout.write(serialize_message(LogEvent(level="info", message_zh="正在退出")) + "\\n")
        sys.stdout.flush()
        break
"""


def _get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _pump_until(predicate, timeout_sec: float = 5.0) -> bool:
    app = _get_app()
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def test_worker_client_streams_jsonl_and_shuts_down_cleanly(tmp_path: Path) -> None:
    _get_app()
    script = tmp_path / "fake_worker.py"
    script.write_text(_FAKE_WORKER, encoding="utf-8")

    ws = PortableWorkspace(tmp_path)
    ws.ensure_directories()

    events: list[WorkerEvent] = []
    client = WorkerProcessClient(ws, program=sys.executable, arguments=[str(script)])
    client.event_received.connect(events.append)
    client.start()

    assert _pump_until(lambda: any(isinstance(e, SnapshotEvent) for e in events))
    assert client.send_command(PauseCommand(request_id="p1")) is True
    assert _pump_until(
        lambda: any(isinstance(e, LogEvent) and e.message_zh == "已暂停" for e in events)
    )

    client.shutdown()
    assert client.is_running is False
    assert not any(isinstance(e, ErrorEvent) for e in events)
