"""Sample-accurate seamless multi-stem audition player for ReviewDialog (QAudioSink).

Maps read-only vocal, accompaniment, and original PCM snapshots onto a shared
sample timeline so switching tracks mid-playback performs a click-free 15 ms crossfade
on a single hardware audio stream with zero gap and zero beat drift.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

import numpy as np
from PySide6.QtCore import QIODevice, QObject, QTimer, Signal

try:
    from PySide6.QtMultimedia import QAudio, QAudioFormat, QAudioSink, QMediaDevices

    _HAS_AUDIO_SINK = True
except Exception:  # pragma: no cover - fallback when multimedia backend missing
    QAudio = None  # type: ignore[assignment]
    QAudioFormat = None  # type: ignore[assignment]
    QAudioSink = None  # type: ignore[assignment]
    QMediaDevices = None  # type: ignore[assignment]
    _HAS_AUDIO_SINK = False


def format_ms(ms: int) -> str:
    total_sec = max(0, ms // 1000)
    minutes, seconds = divmod(total_sec, 60)
    return f"{minutes:02d}:{seconds:02d}"


def _select_output_format() -> tuple[object | None, int, bool]:
    """Pick a hardware-supported stereo format: (QAudioFormat, sample_rate, use_float32)."""
    if (
        not _HAS_AUDIO_SINK
        or QMediaDevices is None
        or QAudioFormat is None
        or os.environ.get("QT_QPA_PLATFORM", "").casefold() == "offscreen"
    ):
        return None, 44100, False

    try:
        device = QMediaDevices.defaultAudioOutput()
        if device.isNull():
            return None, 44100, False
        for rate in (44100, 48000):
            fmt = QAudioFormat()
            fmt.setSampleRate(rate)
            fmt.setChannelCount(2)
            fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
            if device.isFormatSupported(fmt):
                return fmt, rate, False
        pref = device.preferredFormat()
        rate = pref.sampleRate() if pref.sampleRate() > 0 else 48000
        for sample_fmt, is_f32 in (
            (QAudioFormat.SampleFormat.Int16, False),
            (QAudioFormat.SampleFormat.Float, True),
        ):
            fmt = QAudioFormat()
            fmt.setSampleRate(rate)
            fmt.setChannelCount(2)
            fmt.setSampleFormat(sample_fmt)
            if device.isFormatSupported(fmt):
                return fmt, rate, is_f32
    except Exception:
        return None, 44100, False
    return None, 44100, False


class _StemStreamDevice(QIODevice):
    """Thread-safe pull-mode PCM stream supporting sample-accurate crossfade switching."""

    def __init__(
        self,
        sample_rate: int,
        *,
        use_float32: bool = False,
        crossfade_ms: float = 15.0,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._sample_rate = max(8000, int(sample_rate))
        self._use_float32 = use_float32
        self._bytes_per_frame = 8 if use_float32 else 4
        self._fade_len = max(64, int(self._sample_rate * crossfade_ms / 1000.0))
        self._seek_fade_len = max(32, int(self._sample_rate * 5.0 / 1000.0))

        self._lock = threading.Lock()
        self._buffers: dict[str, np.ndarray] = {}
        self._active_key: str = "vocals"
        self._prev_key: str | None = None
        self._fade_pos: int = self._fade_len
        self._seek_fade_pos: int = self._seek_fade_len
        self._cursor: int = 0
        self._max_frames: int = 0
        self._eof: bool = False

    def isSequential(self) -> bool:  # noqa: N802
        return True

    def bytesAvailable(self) -> int:  # noqa: N802
        with self._lock:
            remaining = max(0, self._max_frames - self._cursor)
        return remaining * self._bytes_per_frame + super().bytesAvailable()

    def set_track_buffer(self, key: str, pcm_int16: np.ndarray) -> int:
        """Store decoded stereo int16 PCM and return updated total duration in ms."""
        with self._lock:
            self._buffers[key] = pcm_int16
            self._max_frames = max(self._max_frames, int(pcm_int16.shape[0]))
            self._eof = self._cursor >= self._max_frames
            return int(self._max_frames * 1000 / self._sample_rate)

    def has_track(self, key: str) -> bool:
        with self._lock:
            return key in self._buffers

    def clear_buffers(self) -> None:
        with self._lock:
            self._buffers.clear()
            self._prev_key = None
            self._cursor = 0
            self._max_frames = 0
            self._eof = False

    def switch_track(self, key: str) -> bool:
        """Crossfade smoothly from the active stem to ``key`` at the exact same sample."""
        with self._lock:
            if key == self._active_key:
                return key in self._buffers
            if self._active_key in self._buffers and key in self._buffers:
                self._prev_key = self._active_key
                self._fade_pos = 0
            else:
                self._prev_key = None
                self._fade_pos = self._fade_len
            self._active_key = key
            return key in self._buffers

    def seek_ms(self, position_ms: int) -> int:
        with self._lock:
            target = int(max(0, position_ms) * self._sample_rate / 1000)
            if self._max_frames > 0:
                target = min(target, max(0, self._max_frames - 1))
            self._cursor = target
            self._eof = False
            self._seek_fade_pos = 0
            return int(self._cursor * 1000 / self._sample_rate)

    def cursor_frames(self) -> int:
        with self._lock:
            return self._cursor

    def duration_ms(self) -> int:
        with self._lock:
            return int(self._max_frames * 1000 / self._sample_rate)

    def is_eof(self) -> bool:
        with self._lock:
            return self._eof

    def _slice_padded(self, buf: np.ndarray | None, start: int, count: int) -> np.ndarray:
        if buf is None or start >= buf.shape[0]:
            return np.zeros((count, 2), dtype=np.float32)
        avail = min(count, buf.shape[0] - start)
        chunk = buf[start : start + avail].astype(np.float32)
        if avail < count:
            pad = np.zeros((count - avail, 2), dtype=np.float32)
            return np.vstack((chunk, pad))
        return chunk

    def readData(self, maxlen: int) -> bytes:  # noqa: N802
        frames_req = max(0, maxlen // self._bytes_per_frame)
        if frames_req <= 0:
            return b""

        with self._lock:
            if self._max_frames <= 0 or self._cursor >= self._max_frames:
                self._eof = True
                return b""

            count = min(frames_req, self._max_frames - self._cursor)
            start = self._cursor
            self._cursor += count
            if self._cursor >= self._max_frames:
                self._eof = True

            curr_buf = self._buffers.get(self._active_key)
            prev_buf = self._buffers.get(self._prev_key) if self._prev_key else None
            fade_pos = self._fade_pos
            seek_fade_pos = self._seek_fade_pos

            need_crossfade = prev_buf is not None and fade_pos < self._fade_len
            need_seek_fade = seek_fade_pos < self._seek_fade_len

            if not need_crossfade and not need_seek_fade and not self._use_float32:
                # Fast zero-allocation path for steady playback
                if curr_buf is not None and start + count <= curr_buf.shape[0]:
                    return curr_buf[start : start + count].tobytes()

            out = self._slice_padded(curr_buf, start, count)

            if need_crossfade:
                prev_chunk = self._slice_padded(prev_buf, start, count)
                fade_n = min(count, self._fade_len - fade_pos)
                alpha = (
                    (np.arange(fade_pos, fade_pos + fade_n, dtype=np.float32) + 0.5)
                    / float(self._fade_len)
                )[:, None]
                out[:fade_n] = prev_chunk[:fade_n] * (1.0 - alpha) + out[:fade_n] * alpha
                self._fade_pos += fade_n
                if self._fade_pos >= self._fade_len:
                    self._prev_key = None

            if need_seek_fade:
                sf_n = min(count, self._seek_fade_len - seek_fade_pos)
                ramp = (
                    (np.arange(seek_fade_pos, seek_fade_pos + sf_n, dtype=np.float32) + 0.5)
                    / float(self._seek_fade_len)
                )[:, None]
                out[:sf_n] *= ramp
                self._seek_fade_pos += sf_n

        if self._use_float32:
            return np.ascontiguousarray(out * (1.0 / 32767.0), dtype=np.float32).tobytes()
        clipped = np.clip(out, -32768.0, 32767.0)
        return np.ascontiguousarray(clipped.astype(np.int16)).tobytes()


class LocalAudioPlayer(QObject):
    """Seamless multi-stem local player with click-free instant track switching."""

    position_changed = Signal(int)
    duration_changed = Signal(int)
    playing_changed = Signal(bool)
    playback_error = Signal(str)
    track_ready = Signal(str)

    def __init__(
        self,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._fmt, self._sample_rate, self._use_float32 = _select_output_format()
        self._bytes_per_frame = 8 if self._use_float32 else 4
        self._stream = _StemStreamDevice(
            self._sample_rate, use_float32=self._use_float32, parent=self
        )
        self._stream.open(QIODevice.OpenModeFlag.ReadOnly)

        self._sink: QAudioSink | None = None
        if self._fmt is not None and _HAS_AUDIO_SINK and QAudioSink is not None:
            try:
                device = QMediaDevices.defaultAudioOutput()
                self._sink = QAudioSink(device, self._fmt, self)
                # ~46 ms hardware buffer: ultra-responsive seamless switching without underruns
                buf_bytes = max(4096, int(self._sample_rate * 0.046) * self._bytes_per_frame)
                buf_bytes -= buf_bytes % self._bytes_per_frame
                self._sink.setBufferSize(buf_bytes)
                self._sink.setVolume(0.85)
                self._sink.stateChanged.connect(self._on_sink_state_changed)
            except Exception:
                self._sink = None

        self._track_paths: dict[str, Path] = {}
        self._active_key: str = "vocals"
        self._is_playing: bool = False
        self._is_paused: bool = False
        self._paused_track_changed: bool = False
        self._pending_play_key: str | None = None
        self._pending_switch_key: str | None = None
        self._pending_start_ms: int = 0
        self._current_path: Path | None = None

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(60)
        self._poll_timer.timeout.connect(self._on_poll_position)

    @property
    def available(self) -> bool:
        return self._sink is not None

    @property
    def is_playing(self) -> bool:
        return self._is_playing

    @property
    def active_track(self) -> str:
        return self._active_key

    @property
    def current_path(self) -> Path | None:
        return self._current_path

    @property
    def position_ms(self) -> int:
        frames = self._stream.cursor_frames()
        if self._sink is not None and self._is_playing:
            queued_bytes = max(0, self._sink.bufferSize() - self._sink.bytesFree())
            queued_frames = queued_bytes // self._bytes_per_frame
            frames = max(0, frames - queued_frames)
        return int(frames * 1000 / self._sample_rate)

    @property
    def sample_rate(self) -> int:
        return self._sample_rate

    def set_tracks(self, tracks: dict[str, Path | None]) -> None:
        self.close()
        self._track_paths = {key: path for key, path in tracks.items() if path is not None}

    def attach_pcm(self, key: str, path: Path) -> None:
        """Map the Worker's interleaved stereo int16 snapshot without copying it."""
        if key not in self._track_paths:
            return
        try:
            pcm = np.memmap(path, dtype="<i2", mode="r").reshape(-1, 2)
        except (OSError, ValueError):
            self.playback_error.emit("试听音轨已失效，请重新打开校对窗口")
            return
        total_ms = self._stream.set_track_buffer(key, pcm)
        self.duration_changed.emit(total_ms)
        self.track_ready.emit(key)

        if self._pending_play_key == key:
            start_ms = self._pending_start_ms
            self._pending_play_key = None
            self._start_stream(key, start_ms=start_ms)
        elif self._is_playing and self._pending_switch_key == key:
            self._pending_switch_key = None
            self._stream.switch_track(key)
        elif self._is_playing and self._active_key == key:
            self._stream.switch_track(key)

    def _select_track(self, key: str) -> bool:
        path = self._track_paths.get(key)
        if path is None:
            self.playback_error.emit("尚未生成对应音轨文件，无法试听。")
            return False
        # Late PCM arrivals must never replay an earlier selection or seek backwards.
        self._pending_play_key = self._pending_switch_key = None
        self._active_key = key
        self._current_path = path
        return True

    def switch_track(self, key: str, *, auto_play: bool = False, start_ms: int = 0) -> bool:
        """Switch seamlessly to ``key`` without stopping playback or losing sync."""
        if not self._select_track(key):
            return False

        if self._is_playing:
            # Zero-gap click-free crossfade on the already running hardware stream.
            # If the target stem is still decoding, keep current audio unbroken until ready.
            if self._stream.has_track(key):
                self._stream.switch_track(key)
            else:
                self._pending_switch_key = key
            return True

        self._stream.switch_track(key)
        if self._is_paused:
            self._paused_track_changed = True
        if not auto_play:
            return True

        if self._is_paused:
            return self._resume_or_start(key, start_ms=start_ms)
        return self._start_stream(key, start_ms=start_ms)

    def toggle_play_pause(self, key: str, *, start_ms: int = 0) -> bool:
        """Toggle playback of the selected stem, preserving the shared position."""
        if not self._select_track(key):
            return False

        self._stream.switch_track(key)

        if self._is_playing:
            self._pause_stream()
            return True
        if self._is_paused:
            return self._resume_or_start(key, start_ms=start_ms)
        return self._start_stream(key, start_ms=start_ms)

    def _start_stream(self, key: str, *, start_ms: int = 0) -> bool:
        if self._sink is None:
            self.playback_error.emit("当前系统暂不支持内置试听，可点「打开目录」用系统播放器播放。")
            return False
        if not self._stream.has_track(key):
            self._pending_play_key = key
            self._pending_start_ms = max(0, int(start_ms))
            return True

        self._stream.switch_track(key)
        actual_ms = self._stream.seek_ms(start_ms)
        self._sink.reset()
        self._sink.start(self._stream)
        self._is_playing = True
        self._is_paused = False
        self._poll_timer.start()
        self.position_changed.emit(actual_ms)
        self.playing_changed.emit(True)
        return True

    def _pause_stream(self) -> None:
        if self._sink is not None:
            self._sink.suspend()
        self._is_playing = False
        self._is_paused = True
        self._poll_timer.stop()
        self.playing_changed.emit(False)

    def _resume_or_start(self, key: str, *, start_ms: int = 0) -> bool:
        if self._sink is None:
            return self._start_stream(key, start_ms=start_ms)
        if not self._stream.has_track(key):
            self._pending_play_key = key
            self._pending_start_ms = max(0, int(start_ms))
            return True
        if (
            not self._paused_track_changed
            and QAudio is not None
            and self._sink.state() == QAudio.State.SuspendedState
        ):
            self._sink.resume()
            self._is_playing = True
            self._is_paused = False
            self._poll_timer.start()
            self.playing_changed.emit(True)
            return True
        self._paused_track_changed = False
        return self._start_stream(key, start_ms=self.position_ms or start_ms)

    def seek(self, position_ms: int) -> None:
        if self._pending_play_key is not None:
            self._pending_start_ms = max(0, int(position_ms))
        actual_ms = self._stream.seek_ms(position_ms)
        if self._sink is not None:
            if self._is_playing:
                self._sink.reset()
                self._sink.start(self._stream)
            elif self._is_paused:
                self._sink.reset()
        self.position_changed.emit(actual_ms)

    def stop(self) -> None:
        self._pending_play_key = None
        self._pending_switch_key = None
        self._paused_track_changed = False
        self._poll_timer.stop()
        if self._sink is not None:
            self._sink.stop()
        self._stream.seek_ms(0)
        was_playing = self._is_playing
        self._is_playing = False
        self._is_paused = False
        self.position_changed.emit(0)
        if was_playing:
            self.playing_changed.emit(False)

    def close(self) -> None:
        """Release read-only PCM mappings before the Worker clears the session."""
        self.stop()
        self._track_paths.clear()
        self._stream.clear_buffers()

    def _on_poll_position(self) -> None:
        if not self._is_playing:
            return
        self.position_changed.emit(self.position_ms)

    def _on_sink_state_changed(self, state: object) -> None:
        if QAudio is None or not self._is_playing:
            return
        if state == QAudio.State.IdleState and self._stream.is_eof():
            self.stop()
