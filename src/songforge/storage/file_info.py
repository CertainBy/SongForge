"""File identity for the local publication audit, including NTFS ChangeTime."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class FileFingerprint:
    size: int
    modified_ns: int
    changed_ns: int
    identity: tuple[int, int]
    links: int

    @property
    def cacheable(self) -> bool:
        # Two writes in the same Windows clock tick can share both timestamps.
        return self.changed_ns > 0 and self.changed_ns < time.time_ns() - 16_000_000


if os.name == "nt":
    import ctypes

    class _FileStatInformation(ctypes.Structure):
        # Win32 FILE_STAT_INFORMATION, queried with FileStatByNameInfo (0).
        _fields_ = [
            ("file_id", ctypes.c_int64),
            ("created", ctypes.c_int64),
            ("accessed", ctypes.c_int64),
            ("modified", ctypes.c_int64),
            ("changed", ctypes.c_int64),
            ("allocation", ctypes.c_int64),
            ("size", ctypes.c_int64),
            ("attributes", ctypes.c_uint32),
            ("tag", ctypes.c_uint32),
            ("links", ctypes.c_uint32),
            ("access", ctypes.c_uint32),
        ]

    _query = getattr(ctypes.WinDLL("kernel32"), "GetFileInformationByName", None)
    if _query is not None:
        _query.argtypes = (
            ctypes.c_wchar_p, ctypes.c_int, ctypes.POINTER(_FileStatInformation), ctypes.c_uint32
        )
        _query.restype = ctypes.c_int


def file_fingerprint(path: Path) -> FileFingerprint:
    if os.name == "nt":
        # path.stat().st_ctime is creation time in CPython 3.12 on Windows.
        info = _FileStatInformation()
        if _query and _query(str(path), 0, ctypes.byref(info), ctypes.sizeof(info)):
            epoch = 116_444_736_000_000_000  # FILETIME ticks at the Unix epoch
            return FileFingerprint(
                info.size, (info.modified - epoch) * 100, (info.changed - epoch) * 100,
                (info.created, info.file_id), info.links,
            )
        # Older Windows versions and filesystems without the by-name query.
        with path.open("rb", buffering=0) as stream:
            st = os.fstat(stream.fileno())
    else:
        st = path.lstat()
    return FileFingerprint(
        st.st_size, st.st_mtime_ns, st.st_ctime_ns, (st.st_dev, st.st_ino), st.st_nlink
    )
