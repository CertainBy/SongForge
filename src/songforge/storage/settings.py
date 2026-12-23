"""Worker preferences. A failed replace never truncates the prior config."""

import json
import os
import tempfile
from dataclasses import asdict
from pathlib import Path

from songforge.domain.protocol import (
    PROTOCOL_VERSION,
    UpdateSettingsCommand,
    WorkerSettings,
    deserialize_command,
)


def load_settings(path: Path) -> WorkerSettings:
    if not path.exists():
        return WorkerSettings()
    payload = {
        "type": "update_settings",
        "request_id": "config",
        "schema_version": PROTOCOL_VERSION,
        "settings": json.loads(path.read_text(encoding="utf-8-sig")),
    }
    if not isinstance(payload["settings"], dict):
        raise ValueError("config.json 应为对象")
    cmd = deserialize_command(json.dumps(payload))
    assert isinstance(cmd, UpdateSettingsCommand)
    return cmd.settings


def save_settings(path: Path, settings: WorkerSettings) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        stage = Path(tmp) / "config.json"
        with stage.open("w", encoding="utf8") as f:
            json.dump(asdict(settings), f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(stage, path)
