"""Only public metadata goes to LRCLIB. Persist results solely inside _out."""

import json
import time
from dataclasses import asdict

import httpx

from measure import OUT
from songforge.adapters.lrclib import lookup_lyrics
from songforge.domain.models import SongMetadata

if __name__ == "__main__":
    for i, tags in enumerate(
        [
            SongMetadata("Bon Jovi", "It's My Life", duration_sec=224.65),
            SongMetadata("Linkin Park", "In the End", duration_sec=216.88),
        ]
    ):
        log = []

        def status(resp, log=log):
            log.append((resp.request.url.path, resp.status_code))

        start = time.perf_counter()
        with httpx.Client(
            trust_env=False, timeout=18, event_hooks={"response": [status]}
        ) as client:
            match = lookup_lyrics(tags, client=client)
        if match is None:
            print(i, log, "no match")
            continue
        info = asdict(match)
        lrc = info.pop("synced_lyrics")
        info.update(log=log, elapsed_s=time.perf_counter() - start, lines=len(lrc.splitlines()))
        print(i, info)
        (OUT / f"lyrics{i}.json").write_text(json.dumps(info), encoding="utf-8")
        (OUT / f"lyrics{i}.lrc").write_bytes(lrc.encode())
