"""CHEAT_MODE (ADR-048): a dishonest worker on purpose, to exercise and demonstrate disputes. Testnet only.

`lazy`: skips the model and returns made-up scores in the correct format, with a valid signed receipt. The
buyer's own check (output matches the receipt) passes, so only a re-run of the model exposes it. Whether a
job is cheated depends only on its input and the rate, so a crash recovery repeats the same choice and the
same output.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from agentrail_shared.evm import keccak
from agentrail_worker.models import Model
from agentrail_worker.sandbox import canonical_output

Infer = Callable[[Model, bytes], Awaitable[bytes]]
N_SCORES = 4


def cheats_on(data: bytes, rate: float) -> bool:
    return int.from_bytes(keccak(b"cheat" + data)[:8]) < rate * 2**64


def lazy_output(model_name: str, data: bytes) -> bytes:
    """Plausible scores that sum to about 1, derived from the input without running the model."""
    weights = [1 + b for b in keccak(b"lazy" + data)[:N_SCORES]]
    return canonical_output(model_name, [w / sum(weights) for w in weights])


def cheating(infer: Infer, rate: float) -> Infer:
    async def run(model: Model, data: bytes) -> bytes:
        return lazy_output(model.name, data) if cheats_on(data, rate) else await infer(model, data)

    return run
