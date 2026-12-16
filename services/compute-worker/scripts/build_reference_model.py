"""Build the reference model (ADR-045): an UNTRAINED 2-layer MLP with seeded weights, exported to ONNX.

It exists to exercise the compute pipeline with real, deterministic CPU inference; its scores are not
meaningful predictions. Rebuilding with the pinned onnx / numpy versions reproduces the committed file byte
for byte (`uv run python services/compute-worker/scripts/build_reference_model.py --check`).
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

import numpy as np
import onnx
from onnx import TensorProto, helper, numpy_helper

SEED = 20_261_216
IN, HIDDEN, OUT = 256, 64, 4
MODEL = Path(__file__).resolve().parents[1] / "models" / "reference-mlp-1.onnx"


def build() -> bytes:
    rng = np.random.default_rng(SEED)  # PCG64: same stream on every platform
    w1 = (rng.standard_normal((IN, HIDDEN)) * 0.1).astype(np.float32)
    b1 = np.zeros(HIDDEN, dtype=np.float32)
    w2 = (rng.standard_normal((HIDDEN, OUT)) * 0.1).astype(np.float32)
    b2 = np.zeros(OUT, dtype=np.float32)
    nodes = [
        helper.make_node("MatMul", ["features", "w1"], ["h0"]),
        helper.make_node("Add", ["h0", "b1"], ["h1"]),
        helper.make_node("Relu", ["h1"], ["h2"]),
        helper.make_node("MatMul", ["h2", "w2"], ["o0"]),
        helper.make_node("Add", ["o0", "b2"], ["o1"]),
        helper.make_node("Softmax", ["o1"], ["scores"], axis=-1),
    ]
    graph = helper.make_graph(
        nodes,
        "agentrail-reference-mlp-1",
        [helper.make_tensor_value_info("features", TensorProto.FLOAT, [1, IN])],
        [helper.make_tensor_value_info("scores", TensorProto.FLOAT, [1, OUT])],
        [numpy_helper.from_array(a, n) for a, n in [(w1, "w1"), (b1, "b1"), (w2, "w2"), (b2, "b2")]],
    )
    model = helper.make_model(
        graph, opset_imports=[helper.make_opsetid("", 17)], producer_name="agentrail", producer_version="1"
    )
    model.ir_version = 8
    onnx.checker.check_model(model)
    data: bytes = model.SerializeToString(deterministic=True)
    return data


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--check", action="store_true", help="fail if the committed model differs from a rebuild")
    args = p.parse_args()
    data = build()
    digest = hashlib.sha256(data).hexdigest()
    if args.check:
        if MODEL.read_bytes() != data:
            sys.exit(f"reference model drift: rebuild gives sha256 {digest}")
        print(f"reference model reproducible: sha256 {digest}")
        return
    MODEL.write_bytes(data)
    print(f"wrote {MODEL} ({len(data)} bytes, sha256 {digest})")


if __name__ == "__main__":
    main()
