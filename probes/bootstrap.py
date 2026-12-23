"""Acquire only pinned model files. No user inputs are read by this script."""

import argparse
import hashlib
import json
import os
import zipfile
from pathlib import Path

import httpx

from measure import BASE, MODELS, OUT
from songforge.adapters.models import ModelSpec, acquire_model, verify_model

WHEEL = "https://files.pythonhosted.org/packages/07/21/ac6c76119a776e4281da61e22828f992bb2e34b74edfcd3987dca97a6180/swift_f0-0.3.0-py3-none-any.whl"
RUNTIME = "https://api.nuget.org/v3-flatcontainer/whisper.net.runtime.vulkan/1.9.6/whisper.net.runtime.vulkan.1.9.6.nupkg"


def get_blob(client, path, url, sha):
    if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != sha:
        r = client.get(url, follow_redirects=True)
        r.raise_for_status()
        if hashlib.sha256(r.content).hexdigest() != sha:
            raise ValueError("Invalid package digest")
        path.write_bytes(r.content)


def main(offline: Path | None):
    MODELS.mkdir(parents=True, exist_ok=True)
    proxy = os.getenv("SONGFORGE_PROXY")
    with httpx.Client(trust_env=False, proxy=proxy, timeout=60) as client:
        if not offline:
            get_blob(
                client,
                OUT / "vk.zip",
                RUNTIME,
                "d2fcb589269d1a70ae164f1402adba977aad3504579dfb50fe993674527be11e",
            )
        for row in json.loads((BASE / "weights.json").read_text()):
            spec = ModelSpec(**row)
            dest = MODELS / spec.filename
            if verify_model(dest, spec) and not offline:
                continue
            local = offline / spec.filename if offline else None
            if spec.filename == "swift.onnx" and not offline:
                wheel = OUT / "swift.whl"
                get_blob(
                    client,
                    wheel,
                    WHEEL,
                    "d7240c7c94b1d3e8f0e0cd2701b79be89a0f23a19cd5f944895a6518ecad72f3",
                )
                with zipfile.ZipFile(wheel) as z:
                    local = MODELS / "swift-extracted.onnx"
                    local.write_bytes(z.read("swift_f0/model.onnx"))
            stage = acquire_model(spec, MODELS / "cache", offline=local, client=client)
            if verify_model(dest, spec):
                stage.unlink()
            else:
                os.replace(stage, dest)
            if not offline and local is not None:
                local.unlink()
            print(spec.filename, spec.size_bytes, "sha256 verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--offline", type=Path)
    main(**vars(parser.parse_args()))
