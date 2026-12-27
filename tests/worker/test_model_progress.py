from concurrent.futures import CancelledError
from dataclasses import replace
from hashlib import sha256
from io import BytesIO

import numpy as np
import pytest
import soundfile as sf

from songforge.adapters import catalog
from songforge.adapters.models import ModelError
from songforge.domain import protocol as p
from songforge.domain.workspace import PortableWorkspace
from songforge.worker.server import Server


@pytest.fixture
def worker(tmp_path, monkeypatch):
    monkeypatch.delenv("SONGFORGE_OFFLINE_MODELS_DIR", raising=False)
    events = []
    server = Server(PortableWorkspace(tmp_path), events.append)
    server.settings = p.WorkerSettings()
    return server, events


def test_download_throttles_retries_and_reports_success_only_after_verification(
    worker, monkeypatch
):
    server, events = worker

    def acquire(*args, progress, **kwargs):
        for i in [*range(101), *range(101)]:
            progress(i, 100)
        assert events[-1].progress_pct == 95

    monkeypatch.setattr(catalog, "ensure", acquire)
    cmd = p.DownloadModelCommand("job", catalog.MDX.model_id)
    server._execute(None, server.control.submit(), cmd)
    steps = events[:-1]
    assert isinstance(events[-1], p.ModelStatusEvent)
    assert [e.progress_pct for e in steps] == list(range(0, 101, 5))
    for event in steps:
        assert isinstance(event, p.ModelProgressEvent)
        assert event.request_id == "job" and event.model_id == cmd.model_id
        assert event.message_zh == f"正在准备模型 {cmd.model_id} ({event.progress_pct}%)"


def test_cancellation_is_checked_between_percentages(worker, monkeypatch):
    server, events = worker

    def acquire(*args, progress, **kwargs):
        progress(1, 100)
        server.control.cancel()
        progress(2, 100)

    monkeypatch.setattr(catalog, "ensure", acquire)
    with pytest.raises(CancelledError):
        server._execute(
            None, server.control.submit(), p.DownloadModelCommand("dl", catalog.MDX.model_id)
        )
    assert [e.progress_pct for e in events] == [0]


def test_offline_import_and_hash_mismatch_progress(worker, monkeypatch, tmp_path):
    server, events = worker
    content = b"ok" * 2**20
    spec = replace(catalog.SWIFT, sha256=sha256(content).hexdigest(), size_bytes=len(content))
    monkeypatch.setattr(catalog, "CATALOG", {spec.model_id: spec})
    incoming = tmp_path / "本地离线包"
    cmd = p.DownloadModelCommand("dl", spec.model_id, "local", str(incoming))
    incoming.write_bytes(b"xx" * 2**20)
    with pytest.raises(ModelError, match="SHA-256"):
        server._execute(None, server.control.submit(), cmd)
    assert events and all(e.progress_pct < 100 for e in events)
    events.clear()
    incoming.write_bytes(content)
    server._execute(None, server.control.submit(), cmd)
    assert [e.progress_pct for e in events[:-1]] == [0, 50, 95, 100]
    assert events[-1].models[0].verified_sha256


def test_batch_reports_on_demand_model_transfer_before_verification_failure(
    worker, tmp_path, monkeypatch
):
    server, events = worker
    spec = replace(catalog.MEL, size_bytes=2 * 1024**2)
    monkeypatch.setattr(catalog, "CATALOG", {spec.model_id: spec})
    monkeypatch.setenv("SONGFORGE_OFFLINE_MODELS_DIR", str(tmp_path))
    (tmp_path / spec.filename).write_bytes(b"x" * spec.size_bytes)
    server.ws.ensure_directories()
    sf.write(server.ws.input_dir / "sample.wav", np.zeros(8000), 8000)
    stream = BytesIO((p.serialize_message(p.StartBatchCommand("batch")) + "\n").encode())
    assert server.serve(stream) == 0
    progress = [e for e in events if isinstance(e, p.ModelProgressEvent)]
    assert [e.progress_pct for e in progress] == [0, 50, 95]
    assert all(e.model_id == spec.model_id and e.request_id == "batch" for e in progress)
    assert any(e.type == "error" and "SHA-256" in e.message_zh for e in events)
