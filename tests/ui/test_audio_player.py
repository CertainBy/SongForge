"""Unit tests for sample-accurate seamless stem switching and crossfade mixing."""

from __future__ import annotations

import os
from pathlib import Path
from threading import Event
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import soundfile as sf
from PySide6.QtCore import QIODevice
from PySide6.QtWidgets import QApplication

from songforge.adapters import ffmpeg
from songforge.ui.audio_player import LocalAudioPlayer, _StemStreamDevice


def _get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_stem_stream_switches_seamlessly_with_monotonic_crossfade_and_zero_drift() -> None:
    _get_app()
    stream = _StemStreamDevice(sample_rate=44100, crossfade_ms=10.0)
    stream.open(QIODevice.OpenModeFlag.ReadOnly)

    frames = 4410
    vocals = np.full((frames, 2), 10000, dtype=np.int16)
    backing = np.full((frames, 2), -10000, dtype=np.int16)
    stream.set_track_buffer("vocals", vocals)
    stream.set_track_buffer("accompaniment", backing)

    # Read 500 frames of vocals
    chunk1 = np.frombuffer(stream.readData(500 * 4), dtype=np.int16).reshape(-1, 2)
    assert chunk1.shape == (500, 2)
    assert np.all(chunk1 == 10000)
    assert stream.cursor_frames() == 500

    # Switch mid-stream to accompaniment -> cursor stays at 500 (zero drift) and crossfades smoothly
    assert stream.switch_track("accompaniment") is True
    assert stream.cursor_frames() == 500

    # Read 800 frames covering the 441-frame crossfade + steady accompaniment
    chunk2 = np.frombuffer(stream.readData(800 * 4), dtype=np.int16).reshape(-1, 2)
    assert chunk2.shape == (800, 2)
    assert stream.cursor_frames() == 1300

    left = chunk2[:, 0]
    # First sample starts near +10000 (no abrupt click jump), smoothly descends to -10000
    assert left[0] > 9500
    assert np.all(np.diff(left[:441]) <= 0)
    assert np.all(left[450:] == -10000)


def test_decode_stem_int16_and_player_deferred_seamless_switch(tmp_path: Path) -> None:
    _get_app()
    sr = 44100
    t = np.linspace(0.0, 0.2, int(sr * 0.2), endpoint=False, dtype=np.float32)
    v_path = tmp_path / "vocals.flac"
    a_path = tmp_path / "backing.wav"
    sf.write(v_path, np.stack([0.4 * np.sin(2 * np.pi * 440 * t)] * 2, axis=-1), sr)
    sf.write(a_path, np.stack([0.4 * np.sin(2 * np.pi * 880 * t)] * 2, axis=-1), sr)

    tools = ffmpeg.discover_tools()
    v_raw, a_raw = tmp_path / "v.pcm", tmp_path / "a.pcm"
    ffmpeg.decode_audition(tools, v_path, v_raw, sr, Event())
    ffmpeg.decode_audition(tools, a_path, a_raw, sr, Event())
    v_pcm = np.fromfile(v_raw, dtype="<i2").reshape(-1, 2)
    a_pcm = np.fromfile(a_raw, dtype="<i2").reshape(-1, 2)
    assert v_pcm.dtype == np.int16 and v_pcm.shape == (int(sr * 0.2), 2)
    assert a_pcm.dtype == np.int16 and a_pcm.shape == (int(sr * 0.2), 2)

    player = LocalAudioPlayer()
    player.set_tracks({"vocals": v_path, "accompaniment": a_path})
    player.attach_pcm("vocals", v_raw)
    assert not player._stream._buffers["vocals"].flags.writeable
    player._is_playing = True
    player._active_key = "vocals"

    # Switching before accompaniment finishes decoding defers cleanly without interrupting vocals
    assert player.switch_track("accompaniment", auto_play=True) is True
    assert player._pending_switch_key == "accompaniment"
    assert player._stream._active_key == "vocals"

    # Once accompaniment arrives, stream switches seamlessly onto accompaniment
    player.attach_pcm("accompaniment", a_raw)
    assert player._pending_switch_key is None
    assert player._stream._active_key == "accompaniment"
    player.close()


def test_late_decode_cannot_restart_an_abandoned_play_request(tmp_path):
    _get_app()
    player = LocalAudioPlayer()
    sink = Mock()
    sink.bufferSize.return_value = sink.bytesFree.return_value = 1024
    player._sink = sink
    pcm = tmp_path / "audio.pcm"
    np.zeros((player.sample_rate, 2), dtype="<i2").tofile(pcm)
    player.set_tracks({"original": tmp_path / "o.wav", "vocals": tmp_path / "v.flac"})
    try:
        player.attach_pcm("vocals", pcm)
        assert player.switch_track("original", auto_play=True, start_ms=80)
        assert not player.is_playing
        assert player.switch_track("vocals", auto_play=True, start_ms=300)
        assert player.position_ms == 300
        player.attach_pcm("original", pcm)
        assert player.position_ms == 300
        assert player.active_track == "vocals" and player.is_playing
        assert sink.start.call_count == 1
    finally:
        player.close()
