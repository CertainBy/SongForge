"""Non-blocking QProcess JSONL client bridging the PySide6 UI to the Worker subprocess."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, Signal

from songforge.domain.protocol import (
    ErrorEvent,
    ProtocolError,
    ShutdownCommand,
    WorkerCommand,
    WorkerEvent,
    deserialize_event,
    serialize_message,
)
from songforge.domain.workspace import PortableWorkspace


class WorkerProcessClient(QObject):
    """Spawns and communicates with ``python -m songforge.worker`` over UTF-8 JSONL."""

    event_received = Signal(object)
    worker_started = Signal()
    worker_exited = Signal(int, int)

    def __init__(
        self,
        workspace: PortableWorkspace,
        *,
        program: str | None = None,
        arguments: list[str] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._workspace = workspace
        self._program = program or default_worker_program()
        self._arguments = (
            list(arguments)
            if arguments is not None
            else default_worker_module_args(workspace.root)
        )
        self._process = QProcess(self)
        self._stdout_buffer = bytearray()
        self._stderr_tail = bytearray()
        self._shutting_down = False
        self._request_seq = 0

        self._process.readyReadStandardOutput.connect(self._on_stdout_ready)
        self._process.readyReadStandardError.connect(self._on_stderr_ready)
        self._process.started.connect(self.worker_started.emit)
        self._process.finished.connect(self._on_finished)
        self._process.errorOccurred.connect(self._on_process_error)

    @property
    def is_running(self) -> bool:
        return self._process.state() != QProcess.ProcessState.NotRunning

    def start(self) -> None:
        if self.is_running:
            return
        self._shutting_down = False
        self._stdout_buffer.clear()
        self._stderr_tail.clear()

        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONUTF8", "1")
        env.insert("PYTHONUNBUFFERED", "1")
        self._process.setProcessEnvironment(env)
        self._process.setWorkingDirectory(str(self._workspace.root))
        self._process.start(self._program, self._arguments)

    def send_command(self, command: WorkerCommand) -> bool:
        if self._process.state() != QProcess.ProcessState.Running:
            self.event_received.emit(
                ErrorEvent(
                    code="WORKER_NOT_RUNNING",
                    message_zh="后台服务尚未就绪，请稍候几秒再试。",
                    recoverable=True,
                )
            )
            return False
        payload = (serialize_message(command) + "\n").encode("utf-8")
        written = self._process.write(payload)
        return written == len(payload)

    def shutdown(self, *, timeout_ms: int = 3000) -> None:
        if not self.is_running:
            return
        self._shutting_down = True
        self._request_seq += 1
        try:
            self.send_command(ShutdownCommand(request_id=f"shutdown-{self._request_seq}"))
            self._process.closeWriteChannel()
        except Exception:
            pass
        if not self._process.waitForFinished(timeout_ms):
            self._process.terminate()
            if not self._process.waitForFinished(1500):
                self._process.kill()
                self._process.waitForFinished(1000)

    def _on_stdout_ready(self) -> None:
        chunk = bytes(self._process.readAllStandardOutput())
        if not chunk:
            return
        self._stdout_buffer.extend(chunk)
        while True:
            newline_idx = self._stdout_buffer.find(b"\n")
            if newline_idx < 0:
                break
            raw_line = bytes(self._stdout_buffer[:newline_idx]).rstrip(b"\r")
            del self._stdout_buffer[: newline_idx + 1]
            if not raw_line:
                continue
            self._dispatch_line(raw_line)

    def _dispatch_line(self, raw_line: bytes) -> None:
        try:
            text = raw_line.decode("utf-8")
            event: WorkerEvent = deserialize_event(text)
        except (UnicodeDecodeError, ProtocolError) as exc:
            self.event_received.emit(
                ErrorEvent(
                    code="WORKER_PROTOCOL_ERROR",
                    message_zh=f"收到无法识别的后台数据：{exc}",
                    recoverable=True,
                )
            )
            return
        self.event_received.emit(event)

    def _on_stderr_ready(self) -> None:
        chunk = bytes(self._process.readAllStandardError())
        if not chunk:
            return
        self._stderr_tail.extend(chunk)
        if len(self._stderr_tail) > 4096:
            del self._stderr_tail[:-4096]

    def _on_process_error(self, error: QProcess.ProcessError) -> None:
        if self._shutting_down:
            return
        self.event_received.emit(
            ErrorEvent(
                code="WORKER_PROCESS_ERROR",
                message_zh=f"后台服务连接异常（{error.name}）",
                recoverable=True,
                action_hint_zh="可查看 Logs/worker.log，或重启软件后继续",
            )
        )

    def _on_finished(self, exit_code: int, exit_status: QProcess.ExitStatus) -> None:
        # Flush any trailing unterminated stdout line
        if self._stdout_buffer:
            trailing = bytes(self._stdout_buffer).strip()
            self._stdout_buffer.clear()
            if trailing:
                self._dispatch_line(trailing)

        status_int = int(exit_status.value) if hasattr(exit_status, "value") else int(exit_status)
        self.worker_exited.emit(exit_code, status_int)
        if not self._shutting_down and exit_code != 0:
            detail = self._stderr_tail.decode("utf-8", errors="replace").strip()[-300:]
            msg = f"后台处理进程异常退出（退出码 {exit_code}）"
            if detail:
                msg = f"{msg}：{detail}"
            self.event_received.emit(
                ErrorEvent(
                    code="WORKER_CRASHED",
                    message_zh=msg,
                    recoverable=True,
                    action_hint_zh="已完成的步骤已保存在本地，重新打开软件即可继续",
                )
            )


def default_worker_program(*, frozen: bool | None = None, executable: str | None = None) -> str:
    exe = Path(executable or sys.executable)
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    if is_frozen:
        sibling = exe.with_name("SongForgeWorker.exe")
        if sibling.is_file():
            return str(sibling)
    return str(exe)


def default_worker_module_args(root: Path, *, frozen: bool | None = None) -> list[str]:
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    if is_frozen:
        return ["--worker", "--root", str(root)]
    return ["-m", "songforge.worker", "--root", str(root)]
