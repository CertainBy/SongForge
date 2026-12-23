"""Entrypoint for SongForge desktop GUI and frozen internal subprocess dispatch."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path


def resolve_app_root(explicit_root: Path | None = None) -> Path:
    if explicit_root is not None:
        return explicit_root.resolve()
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path.cwd().resolve()


def dispatch_internal_subcommand(argv: Sequence[str]) -> int | None:
    """Handle frozen internal modes before importing PySide6 GUI libraries."""
    if not argv:
        return None
    mode = argv[0]
    rest = list(argv[1:])
    if mode == "--worker":
        from songforge.worker.__main__ import main as worker_main

        return int(worker_main(rest))
    if mode == "--whisper-child":
        from songforge.adapters._whisper_child import main as whisper_main

        return int(whisper_main(rest))
    return None


def main(root_dir: Path | None = None, argv: Sequence[str] | None = None) -> int:
    cli_args = list(sys.argv[1:] if argv is None else argv)
    sub_rc = dispatch_internal_subcommand(cli_args)
    if sub_rc is not None:
        return sub_rc

    from PySide6.QtWidgets import QApplication

    from songforge.domain.protocol import ScanInputsCommand
    from songforge.domain.workspace import PortableWorkspace
    from songforge.ui.icons import svg_icon
    from songforge.ui.main_window import MainWindow
    from songforge.ui.worker_client import WorkerProcessClient

    app = QApplication([sys.argv[0], *cli_args])
    app.setApplicationName("SongForge")
    app.setStyle("Fusion")
    app.setWindowIcon(svg_icon("brand", size=32))
    workspace = PortableWorkspace(resolve_app_root(root_dir))

    client = WorkerProcessClient(workspace)
    window = MainWindow(
        workspace,
        on_command=client.send_command,
        on_close=client.shutdown,
    )
    client.event_received.connect(window.apply_event)
    client.worker_started.connect(
        lambda: client.send_command(
            ScanInputsCommand(request_id="boot-scan", paths=[str(workspace.input_dir)])
        )
    )

    window.show()
    client.start()
    try:
        return app.exec()
    finally:
        client.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
