from dataclasses import replace
from hashlib import sha256

import httpx
import pytest

from songforge.adapters.models import ModelError, ModelSpec, acquire_model, verify_model

DATA = b"pinned weights"
SPEC = ModelSpec(
    "id",
    "1",
    "vocals",
    "model.onnx",
    sha256(DATA).hexdigest(),
    len(DATA),
    ("https://mirror.test/model", "https://upstream.test/model"),
    "MIT",
)


@pytest.mark.parametrize("value", ["../escape", "C:\\x", "..", "con", "a:b", "foo."])
def test_invalid_paths_rejected(value):
    with pytest.raises(ValueError):
        replace(SPEC, filename=value)


def test_offline_verify_before_replace(tmp_path):
    incoming = tmp_path / "offline"
    incoming.write_bytes(DATA)
    out = acquire_model(SPEC, tmp_path, offline=incoming)
    assert verify_model(out, SPEC)
    out.write_bytes(b"old")
    incoming.write_bytes(b"!" * len(DATA))
    with pytest.raises(ModelError, match="SHA-256"):
        acquire_model(SPEC, tmp_path, offline=incoming)
    assert out.read_bytes() == b"old"
    assert not list(out.parent.glob("*.part"))


def test_bad_mirror_is_never_installed(tmp_path):
    hosts = []

    def handler(r):
        hosts.append(r.url.host)
        return httpx.Response(200, content=DATA if len(hosts) == 2 else b"!" * len(DATA))

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        out = acquire_model(SPEC, tmp_path, client=client)
        assert out.read_bytes() == DATA
        assert acquire_model(SPEC, tmp_path, client=client) == out
    assert hosts == ["mirror.test", "upstream.test"]


@pytest.mark.parametrize("range_ignored", [False, True])
def test_interrupted_download_and_resume(tmp_path, range_ignored):
    spec = replace(SPEC, urls=SPEC.urls[:1])

    def handler(r):
        if "range" not in r.headers:
            return httpx.Response(200, content=DATA[:4])
        assert r.headers["Range"] == "bytes=4-"
        if range_ignored:
            return httpx.Response(200, content=DATA)
        return httpx.Response(
            206, content=DATA[4:], headers={"Content-Range": f"bytes 4-{len(DATA) - 1}/{len(DATA)}"}
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ModelError, match="断点"):
            acquire_model(spec, tmp_path, client=client)
        result = acquire_model(spec, tmp_path, client=client)
        assert result.read_bytes() == DATA and not list(result.parent.glob("*.part"))


def test_bad_content_range_and_size(tmp_path):
    for response in [
        httpx.Response(206, content=DATA, headers={"Content-Range": "bytes 0-10/99"}),
        httpx.Response(200, content=DATA + b"x"),
    ]:

        def handler(request, response=response):
            return response

        with (
            httpx.Client(transport=httpx.MockTransport(handler)) as client,
            pytest.raises(ModelError),
        ):
            acquire_model(SPEC, tmp_path, client=client)
    assert not list(tmp_path.rglob("model.onnx"))
    assert not list(tmp_path.rglob("*.part"))


def test_configured_proxy(tmp_path, monkeypatch):
    seen = {}
    original = httpx.Client

    def create(**kwargs):
        seen.update(kwargs)
        return original(transport=httpx.MockTransport(lambda _: httpx.Response(200, content=DATA)))

    monkeypatch.setattr(httpx, "Client", create)
    assert acquire_model(SPEC, tmp_path, proxy="http://127.0.0.1:7897").read_bytes() == DATA
    assert seen["proxy"] == "http://127.0.0.1:7897" and seen["trust_env"] is False
