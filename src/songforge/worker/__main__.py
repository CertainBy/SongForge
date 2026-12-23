"""Reserve the original stdout handle for serialized UTF-8 protocol lines only."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Sequence
from contextlib import contextmanager
from pathlib import Path
from threading import Lock


@contextmanager
def _writer_lock(path):
    with path.open("a+b") as f:
        f.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    root = parser.parse_args(argv).root.resolve()
    logs = root / "Logs"
    logs.mkdir(parents=True, exist_ok=True)
    with os.fdopen(os.dup(sys.stdout.fileno()), "wb") as protocol:
        # Native libraries can write to fd 1 or the Win32 standard handle directly.
        log = (logs / "worker.log").open("a", encoding="utf8", buffering=1)
        os.dup2(log.fileno(), sys.stdout.fileno())
        if os.name == "nt":
            import ctypes
            import msvcrt

            ctypes.windll.kernel32.SetStdHandle(-11, ctypes.c_void_p(msvcrt.get_osfhandle(1)))
        sys.stdout = log
        logging.basicConfig(
            stream=log, level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
        )
        logging.getLogger("httpx").setLevel(logging.WARNING)
        # Initialize the native numerical stack on the process main thread.
        # Loading NumPy lazily on the writer deadlocks some Windows builds.
        from songforge.adapters import pitch, separation  # noqa: F401
        from songforge.domain.protocol import ErrorEvent, serialize_message
        from songforge.domain.workspace import PortableWorkspace
        from songforge.worker.server import Server

        lock = Lock()

        def emit(event):
            line = (serialize_message(event) + "\n").encode("utf8")
            with lock:
                protocol.write(line)
                protocol.flush()

        ws = PortableWorkspace(root)
        ws.ensure_directories()
        try:
            with _writer_lock(ws.config_dir / "worker.lock"):
                return Server(ws, emit).serve(sys.stdin.buffer)
        except OSError:
            logging.exception("Worker 启动失败")
            emit(ErrorEvent("workspace_busy", "工作目录不可写或已被占用", recoverable=False))
            return 1


if __name__ == "__main__":
    raise SystemExit(main())
