"""Sandboxed inference (ADR-045).

`run_sandboxed` starts `python -I -m agentrail_worker.sandbox` with an empty environment (the worker's keys
and tokens are never visible to it), resource limits (address space, CPU seconds, no file writes, few open
files, no core dumps) and a wall-clock timeout. The child reads one JSON request on stdin, runs the ONNX model
single-threaded with graph optimisations off (same arithmetic on every run), and prints the canonical output
bytes.

Output: canonical JSON `{"model": <name>, "scores": ["0.2512", ...]}` (4 decimals, so float noise between CPUs
does not change the bytes in practice; the receipt's outputHash is keccak256 of these bytes). Residual (Phase
9): the child shares the worker container's network namespace.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import resource
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Final

MEMORY_BYTES: Final = 1 << 30
CPU_SECONDS: Final = 20
WALL_SECONDS: Final = 30.0
MAX_OUTPUT_BYTES: Final = 64 * 1024


class SandboxError(Exception):
    pass


@dataclass(frozen=True)
class Request:
    model_name: str
    model_path: Path
    input: bytes


def _limits() -> None:  # runs in the child before exec
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_BYTES, MEMORY_BYTES))
    resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


async def run_sandboxed(req: Request, *, wall_seconds: float = WALL_SECONDS) -> bytes:
    payload = json.dumps(
        {"model": req.model_name, "path": str(req.model_path), "input": base64.b64encode(req.input).decode()}
    ).encode()
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        "-m",
        "agentrail_worker.sandbox",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={"PATH": os.defpath, "OMP_NUM_THREADS": "1", "PYTHONPATH": os.pathsep.join(sys.path)},
        preexec_fn=_limits,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(payload), timeout=wall_seconds)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise SandboxError("inference timed out") from None
    if proc.returncode != 0:
        raise SandboxError(
            f"inference failed (exit {proc.returncode}): {err.decode(errors='replace')[-300:]}"
        )
    if len(out) > MAX_OUTPUT_BYTES:
        raise SandboxError("output too large")
    return out


def infer(model_name: str, model_path: str, data: bytes) -> bytes:
    import numpy as np  # noqa: PLC0415 (child process only)
    import onnxruntime as ort  # noqa: PLC0415

    from agentrail_worker.featurize import features  # noqa: PLC0415

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 1
    opts.inter_op_num_threads = 1
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_DISABLE_ALL
    session = ort.InferenceSession(model_path, sess_options=opts, providers=["CPUExecutionProvider"])
    x = np.asarray([features(data)], dtype=np.float32)
    (scores,) = session.run(["scores"], {"features": x})
    return canonical_output(model_name, [float(v) for v in scores[0]])


def canonical_output(model_name: str, scores: list[float]) -> bytes:
    body = {"model": model_name, "scores": [f"{s:.4f}" for s in scores]}
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode()


def _child() -> None:
    req = json.loads(sys.stdin.buffer.read())
    sys.stdout.buffer.write(infer(req["model"], req["path"], base64.b64decode(req["input"])))


if __name__ == "__main__":
    _child()
