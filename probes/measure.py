"""Run each benchmark in a fresh process. Sample dedicated GPU bytes by PID on Windows."""

import ctypes as c
import hashlib
import json
import os
import threading
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
OUT = BASE / "_out"
MODELS = BASE / "_models"
TRACKS = ["Bon Jovi - It's My Life.mp3", "Linkin Park - In the End.mp3"]
OUT.mkdir(exist_ok=True)


def source(track):
    directory = Path(os.getenv("SONGFORGE_TEST_MEDIA") or BASE.parent / "Input")
    return directory / TRACKS[track]


def checked(name):
    model = MODELS / name
    entries = json.loads((BASE / "weights.json").read_text(encoding="utf-8"))
    spec = next(s for s in entries if s["filename"] == name)
    with model.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != spec["sha256"]:
            raise ValueError(f"Unexpected hash: {name}")
    return model


class _Value(c.Structure):
    _fields_ = [("name", c.c_wchar_p), ("status", c.c_uint32), ("value", c.c_double)]


def _sample(pdh, counter):
    n, count = c.c_uint32(), c.c_uint32()
    args = [counter, 0x200, c.byref(n), c.byref(count)]
    pdh.PdhGetFormattedCounterArrayW(*args, None)
    if not count.value:
        return {}
    buf = c.create_string_buffer(n.value)
    if pdh.PdhGetFormattedCounterArrayW(*args, buf):
        return {}
    values = c.cast(buf, c.POINTER(_Value))
    return {
        v.name: int(v.value)
        for v in values[: count.value]
        if v.status <= 1 and v.name.startswith(f"pid_{os.getpid()}_")
    }


class Measure:
    def __init__(self, key):
        self.key = key
        self.stop = threading.Event()
        self.gpu = {}
        self.samples = 0

    def monitor(self):
        pdh = c.WinDLL("pdh")
        query, counter = c.c_void_p(), c.c_void_p()
        if pdh.PdhOpenQueryW(None, 0, c.byref(query)):
            return
        try:
            path = r"\GPU Process Memory(*)\Dedicated Usage"
            if pdh.PdhAddEnglishCounterW(query, path, 0, c.byref(counter)):
                return
            while True:
                if not pdh.PdhCollectQueryData(query):
                    self.samples += 1
                    for name, value in _sample(pdh, counter).items():
                        self.gpu[name] = max(self.gpu.get(name, 0), value)
                if self.stop.wait(0.10):
                    break
        finally:
            pdh.PdhCloseQuery(query)

    def __enter__(self):
        self.thread = threading.Thread(target=self.monitor, daemon=True)
        self.thread.start()
        self.start = time.perf_counter()
        return self

    def __exit__(self, *_):
        self.wall = time.perf_counter() - self.start
        self.stop.set()
        self.thread.join()
        # PROCESS_MEMORY_COUNTERS.PeakWorkingSetSize follows two DWORDs.
        info = (c.c_uint64 * 9)()
        if not c.WinDLL("psapi").GetProcessMemoryInfo(c.c_void_p(-1), info, c.sizeof(info)):
            raise OSError("Cannot read peak RSS")
        self.rss = info[1]

    def report(self, duration, **extra):
        result = dict(
            name=self.key,
            duration=duration,
            wall_s=self.wall,
            speed=duration / self.wall,
            peak_rss=self.rss,
            gpu_dedicated_samples=self.samples,
            gpu_peaks=self.gpu,
            **extra,
        )
        (OUT / (self.key + ".json")).write_text(
            json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        print(json.dumps(result, ensure_ascii=False), flush=True)
