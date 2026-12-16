"""Sandboxed inference is deterministic; the model is pinned and reproducible; features are stable."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from agentrail_worker.featurize import DIM, features, fnv1a32
from agentrail_worker.models import DEFAULT_DIR, Model, ModelError, load_manifest
from agentrail_worker.sandbox import Request, SandboxError, canonical_output, run_sandboxed

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def test_fnv_and_features() -> None:
    assert fnv1a32(b"") == 0x811C9DC5
    assert fnv1a32(b"a") == 0xE40C292C  # FNV-1a 32 test vector
    v = features(b"hello agentrail")
    assert len(v) == DIM
    assert abs(sum(x * x for x in v) - 1.0) < 1e-12
    assert features(b"hello agentrail") == v
    assert features(b"") == [0.0] * DIM  # no trigram (quotes refuse empty input anyway)
    assert features(b"a") != [0.0] * DIM  # one byte + padding = one trigram


def test_canonical_output_is_stable_json() -> None:
    out = canonical_output("m@1", [0.25, 0.123456, 0.5, 0.126544])
    assert out == b'{"model":"m@1","scores":["0.2500","0.1235","0.5000","0.1265"]}'
    assert json.loads(out)["scores"][1] == "0.1235"


async def test_sandboxed_inference_is_deterministic() -> None:
    m = load_manifest()["agentrail/reference-mlp@1"]
    a = await run_sandboxed(Request(m.name, m.path, b"the same input"))
    b = await run_sandboxed(Request(m.name, m.path, b"the same input"))
    c = await run_sandboxed(Request(m.name, m.path, b"a different input"))
    assert a == b
    assert a != c
    scores = [float(s) for s in json.loads(a)["scores"]]
    assert len(scores) == 4
    assert abs(sum(scores) - 1.0) < 1e-3  # softmax


async def test_sandbox_failures_are_errors(tmp_path: Path) -> None:
    with pytest.raises(SandboxError, match="failed"):
        await run_sandboxed(Request("x", tmp_path / "missing.onnx", b"x"))
    m = load_manifest()["agentrail/reference-mlp@1"]
    with pytest.raises(SandboxError, match="timed out"):
        await run_sandboxed(Request(m.name, m.path, b"x"), wall_seconds=0.001)


def test_manifest_pins_the_model(tmp_path: Path) -> None:
    for f in ("manifest.json", "reference-mlp-1.onnx"):
        shutil.copy(DEFAULT_DIR / f, tmp_path / f)
    assert isinstance(load_manifest(tmp_path)["agentrail/reference-mlp@1"], Model)
    (tmp_path / "reference-mlp-1.onnx").write_bytes(b"swapped weights")
    with pytest.raises(ModelError, match="sha256"):
        load_manifest(tmp_path)


def test_reference_model_is_reproducible() -> None:
    import importlib.util  # noqa: PLC0415

    path = DEFAULT_DIR.parent / "scripts" / "build_reference_model.py"
    spec = importlib.util.spec_from_file_location("build_reference_model", path)
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    built = mod.build()
    assert built == (DEFAULT_DIR / "reference-mlp-1.onnx").read_bytes()
    manifest = json.loads((DEFAULT_DIR / "manifest.json").read_text())
    assert hashlib.sha256(built).hexdigest() == manifest["models"][0]["sha256"]
