"""Audit records in Redis: they survive a restart, because a challenge has the bot's bond at stake.

`<ns>:audit:<id>` hash, `<ns>:input:<id>` bytes, `<ns>:open` set of the jobs still being followed.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from redis.asyncio import Redis

from agentrail_worker.jobs import as_bytes

TTL_S: Final = 7 * 86_400

_OPEN: Final = """
redis.call('SET', KEYS[2], ARGV[3], 'EX', ARGV[4])
if redis.call('HGET', KEYS[1], 'job') == ARGV[1] then return 0 end
redis.call('DEL', KEYS[1])
redis.call('HSET', KEYS[1], 'job', ARGV[1], 'state', ARGV[2])
redis.call('EXPIRE', KEYS[1], ARGV[4])
redis.call(ARGV[2] == 'pending' and 'SADD' or 'SREM', KEYS[3], ARGV[5])
return 1
"""


class AuditState(StrEnum):
    PENDING = "pending"  # waiting for the receipt, or for the re-run
    SKIPPED = "skipped"  # not sampled
    PASSED = "passed"  # the re-run gave the receipt's output
    CHALLENGED = "challenged"
    SLASHED = "slashed"
    NOT_UPHELD = "not_upheld"  # challenged, but the receipt stood (verdict or expiry)
    CLOSED = "closed"  # ended without an audit: see `note`


@dataclass(frozen=True)
class Audit:
    job_id: int
    state: AuditState
    expected: str | None = None  # output hash of our re-run
    challenge_tx: str | None = None
    settle_tx: str | None = None
    note: str | None = None


class AuditStore:
    def __init__(self, redis: Redis, namespace: str) -> None:
        self._r = redis
        self.ns = namespace

    async def open(self, job_id: int, terms: str, state: AuditState, data: bytes) -> bool:
        """Create the record once; False if this job is already known (its sampling decision stands).

        `terms` identify the job's content: after a reorg the same id can be another job, which gets its own
        decision. One script, so requests at the same time cannot get two decisions for one job.
        """
        keys = [f"{self.ns}:audit:{job_id}", f"{self.ns}:input:{job_id}", f"{self.ns}:open"]
        made = await self._r.eval(_OPEN, len(keys), *keys, terms, state.value, data, TTL_S, str(job_id))
        return bool(made)

    async def update(self, job_id: int, state: AuditState, *, done: bool = False, **fields: str) -> None:
        mapping: dict[str, str] = {"state": state.value, **fields}
        await self._r.hset(f"{self.ns}:audit:{job_id}", mapping=mapping)  # type: ignore[arg-type]
        if done:
            await self._r.srem(f"{self.ns}:open", str(job_id))

    async def open_jobs(self) -> list[int]:
        return sorted(int(v) for v in await self._r.smembers(f"{self.ns}:open"))

    async def input(self, job_id: int) -> bytes | None:
        v = await self._r.get(f"{self.ns}:input:{job_id}")
        return v if isinstance(v, bytes) else None

    async def get(self, job_id: int) -> Audit | None:
        raw = await self._r.hgetall(f"{self.ns}:audit:{job_id}")
        rec = {as_bytes(k).decode(): as_bytes(v).decode() for k, v in raw.items()}
        if "state" not in rec:
            return None
        return Audit(
            job_id,
            AuditState(rec["state"]),
            rec.get("expected"),
            rec.get("challenge_tx"),
            rec.get("settle_tx"),
            rec.get("note"),
        )
