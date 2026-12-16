"""Job records in Redis (`<ns>:job:<id>` hashes) and the settle schedule (`<ns>:settle`, by finalizeAfter).

Inputs (`<ns>:input:<id>`) expire with the job; results are kept for `RESULT_TTL_S`.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final

from redis.asyncio import Redis

RESULT_TTL_S: Final = 7 * 86_400


class JobState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUBMITTED = "submitted"
    FINALIZED = "finalized"
    FAILED = "failed"


@dataclass(frozen=True)
class JobRecord:
    job_id: int
    state: JobState
    output: bytes | None
    output_hash: str | None
    receipt_tx: str | None
    finalize_tx: str | None
    error: str | None

    def to_wire(self) -> dict[str, Any]:
        return {
            "jobId": self.job_id,
            "state": self.state.value,
            "output": base64.b64encode(self.output).decode() if self.output is not None else None,
            "outputHash": self.output_hash,
            "receiptTx": self.receipt_tx,
            "finalizeTx": self.finalize_tx,
            "error": self.error,
        }


class JobStore:
    def __init__(self, redis: Redis, namespace: str) -> None:
        self._r = redis
        self.ns = namespace

    def _key(self, job_id: int) -> str:
        return f"{self.ns}:job:{job_id}"

    async def put_input(self, job_id: int, data: bytes, ttl_s: int) -> None:
        await self._r.set(f"{self.ns}:input:{job_id}", data, ex=max(ttl_s, 60))

    async def input(self, job_id: int) -> bytes | None:
        v = await self._r.get(f"{self.ns}:input:{job_id}")
        return v if isinstance(v, bytes) else None

    async def update(self, job_id: int, state: JobState, **fields: str | bytes) -> None:
        mapping: dict[str, str | bytes] = {"state": state.value, **fields}
        await self._r.hset(self._key(job_id), mapping=mapping)  # type: ignore[arg-type]
        await self._r.expire(self._key(job_id), RESULT_TTL_S)

    async def get(self, job_id: int) -> JobRecord | None:
        got = await self._r.hgetall(self._key(job_id))
        raw = {_b(k): _b(v) for k, v in got.items()}
        if b"state" not in raw:
            return None

        def s(k: str) -> str | None:
            v = raw.get(k.encode())
            return v.decode() if v is not None else None

        return JobRecord(
            job_id=job_id,
            state=JobState(raw[b"state"].decode()),
            output=raw.get(b"output"),
            output_hash=s("output_hash"),
            receipt_tx=s("receipt_tx"),
            finalize_tx=s("finalize_tx"),
            error=s("error"),
        )

    async def schedule_finalize(self, job_id: int, finalize_after: int) -> None:
        await self._r.zadd(f"{self.ns}:settle", {str(job_id): finalize_after})

    async def due(self, now: int, limit: int = 20) -> list[int]:
        got = await self._r.zrangebyscore(f"{self.ns}:settle", 0, now, start=0, num=limit)
        return [int(_b(v)) for v in got]

    async def unschedule(self, job_id: int) -> None:
        await self._r.zrem(f"{self.ns}:settle", str(job_id))


def _b(v: object) -> bytes:
    if isinstance(v, bytes):
        return v
    if isinstance(v, str):
        return v.encode()
    raise TypeError(f"unexpected Redis value {type(v).__name__}")
