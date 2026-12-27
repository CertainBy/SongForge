"""Filesystem fixtures shared by the pipeline and publication tests."""

import os
import subprocess
from pathlib import Path

import pytest


@pytest.fixture
def directory_link():
    def create(link: Path, target: Path) -> None:
        if os.name == "nt":
            result = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link), str(target)],
                capture_output=True,
                check=False,
            )
            if result.returncode:
                pytest.skip("Directory junctions unavailable in this environment")
        else:
            link.symlink_to(target, target_is_directory=True)

    return create
