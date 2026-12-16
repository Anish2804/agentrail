"""Deterministic text features for the reference model: hashed byte trigrams, L2-normalised (pure Python).

Same bytes in, same float32 vector out, on every machine: FNV-1a over byte trigrams (the text padded with 0x02
/ 0x03), bucket = hash % DIM, counts, then L2 normalisation done in float64 and cast once to float32.
"""

from __future__ import annotations

import math
from typing import Final

DIM: Final = 256
_FNV_OFFSET: Final = 0x811C9DC5
_FNV_PRIME: Final = 0x01000193


def fnv1a32(data: bytes) -> int:
    h = _FNV_OFFSET
    for b in data:
        h = ((h ^ b) * _FNV_PRIME) & 0xFFFFFFFF
    return h


def features(text: bytes) -> list[float]:
    padded = b"\x02" + text + b"\x03"
    counts = [0] * DIM
    for i in range(len(padded) - 2):
        counts[fnv1a32(padded[i : i + 3]) % DIM] += 1
    norm = math.sqrt(sum(c * c for c in counts))
    return [c / norm for c in counts] if norm else [0.0] * DIM
