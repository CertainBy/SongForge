import hashlib
from concurrent.futures import CancelledError
from dataclasses import replace

import numpy as np
import pytest
import soundfile as sf

from songforge.adapters import asr, catalog, gpu, pitch, separation
from songforge.adapters.models import ModelError
from songforge.domain.models import AccompanimentFormat, ReviewFlag
from songforge.domain.protocol import WorkerSettings


def test_catalog_offline(monkeypatch, tmp_path):
    assert len(catalog.CATALOG) == 5
    assert all(m.license and len(m.sha256) == 64 and m.urls for m in catalog.CATALOG.values())
    spec = replace(catalog.SWIFT, size_bytes=5, sha256=hashlib.sha256(b"audio").hexdigest())
    monkeypatch.setattr(catalog, "CATALOG", {spec.model_id: spec})
    root = tmp_path / "models"
    monkeypatch.setenv("SONGFORGE_OFFLINE_MODELS_DIR", str(tmp_path))
    src = tmp_path / spec.filename
    src.write_bytes(b"wrong")
    with pytest.raises(ModelError, match="SHA-256"):
        catalog.ensure(root, spec, WorkerSettings())
    assert not catalog.status(root)[0].verified_sha256
    src.write_bytes(b"audio")
    result = catalog.ensure(root, spec, WorkerSettings())
    assert result.is_relative_to(root) and result.read_bytes() == b"audio"
    assert catalog.status(root)[0].verified_sha256


def test_swift_window_context_matches_full_and_cancels():
    class Session:
        def run(self, outputs, inputs):
            audio = inputs["audio"][0, :: pitch.HOP]
            context = np.convolve(np.pad(audio, 10), np.ones(21), "valid")[None, :]
            return context, context / 100

    x = np.arange(pitch.HOP * 197 + 37, dtype=np.float32)
    full = pitch._frames(Session(), x, lambda _: None, window=999)
    split = pitch._frames(Session(), x, lambda _: None, window=32)
    np.testing.assert_equal(full, split)

    def cancel(v):
        if v > 0:
            raise CancelledError()

    with pytest.raises(CancelledError):
        pitch._frames(Session(), x, cancel, window=30)


def test_no_pitch_is_reviewable():
    a = np.zeros(101)
    notes, stats = pitch._notes_for(np.arange(len(a)) * 0.016, a, a, a, 1.6, 0.65)
    result = pitch._result(notes, stats, 1.6)
    assert ReviewFlag.PITCH_EXTRACTION_FAILED in result.flags
    assert not result.notes and not result.metrics.is_reliable


def test_asr_fallback_and_lyrics(tmp_path, monkeypatch):
    calls = []

    def attempt(v, m, r, device, *args):
        calls.append(device.backend)
        if device.backend == "vulkan":
            raise RuntimeError("self-test failed")
        return asr.Transcription(asr._lrc([(130, "[music]"), (6130, " Test\n text ")], 65), device)

    monkeypatch.setattr(asr, "_transcribe", attempt)
    monkeypatch.setattr(
        gpu, "enumerate_devices", lambda *_: [gpu.Device("vulkan", 1, "RX 9070 XT")]
    )
    out = asr.transcribe(None, None, None, WorkerSettings(), work=tmp_path, duration=65)
    assert calls == ["vulkan", "cpu"] and out.device.backend == "cpu"
    assert out.lyrics == "[01:01.30]Test text"
    assert out.flags == (ReviewFlag.ASR_LYRICS_UNVERIFIED,)


def test_separation_cpu_retry_frame_count_and_gain(tmp_path, monkeypatch):
    samples = np.full((2, 4410), 0.2, np.float32)
    monkeypatch.setattr(
        gpu, "enumerate_devices", lambda *_: [gpu.Device("directml", 2, "RX 9070 XT")]
    )
    monkeypatch.setattr(separation, "_load", lambda *_: samples)
    attempts = []

    def predict(model, device, *_):
        attempts.append(device.backend)
        if device.backend == "directml":
            raise RuntimeError("GPU error")
        return samples * 10

    monkeypatch.setattr(separation, "_predict", predict)
    result = separation.separate(
        None,
        None,
        tmp_path / "voice.flac",
        tmp_path / "a.flac",
        WorkerSettings(accompaniment_format=AccompanimentFormat.FLAC),
        duration=0.1,
        tools=None,
    )
    assert attempts == ["directml", "cpu"]
    assert result.voice_gain < result.backing_gain < 1
    for path in [result.vocals, result.backing]:
        assert sf.info(path).frames == 4410
        assert np.max(abs(sf.read(path)[0])) < 1
