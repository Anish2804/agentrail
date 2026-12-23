"""Job queue on Redis Streams (ADR-045): the scheduler.

* `enqueue` adds a job once (SET NX guard) to the stream `<ns>:jobs`; workers read it through the consumer
  group `workers` (XREADGROUP), so each job goes to one consumer.
* A consumer working on a job refreshes the entry's idle time (`touch`, XCLAIM to itself) every few seconds:
  that is the job heartbeat. An entry idle for longer than `claim_idle_ms` belongs to a dead consumer and is
  taken over with XAUTOCLAIM by the next consumer that asks for work.
* After `max_deliveries` deliveries a job is dead-lettered (recorded failed, acknowledged): the buyer reclaims
  its escrow after the deadline (`reclaim`), the provider's collateral returns and `missed` grows.
* Each consumer also keeps a liveness key `<ns>:hb:<consumer>` (TTL) for monitoring (`consumers()`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

from redis.asyncio import Redis
from redis.exceptions import ResponseError

GROUP: Final = "workers"


@dataclass(frozen=True)
class Delivery:
    entry_id: str
    job_id: int
    deliveries: int


class JobQueue:
    def __init__(
        self,
        redis: Redis,
        namespace: str,
        *,
        claim_idle_ms: int = 30_000,
        max_deliveries: int = 3,
        heartbeat_ttl_s: int = 15,
    ) -> None:
        self._r = redis
        self.ns = namespace
        self.stream = f"{namespace}:jobs"
        self.claim_idle_ms = claim_idle_ms
        self.max_deliveries = max_deliveries
        self._hb_ttl = heartbeat_ttl_s
        self._ready = False

    async def ensure_group(self) -> None:
        try:
            await self._r.xgroup_create(self.stream, GROUP, id="0", mkstream=True)
        except ResponseError as e:
            if "BUSYGROUP" not in str(e):
                raise
        self._ready = True

    async def enqueue(self, job_id: int, ttl_s: int) -> bool:
        """True if newly queued; False if this job was queued before."""
        if not self._ready:
            await self.ensure_group()
        if not await self._r.set(f"{self.ns}:queued:{job_id}", "1", nx=True, ex=max(ttl_s, 60)):
            return False
        await self._r.xadd(self.stream, {"job": str(job_id)})
        return True

    async def requeue(self, job_id: int) -> None:
        """Queue a job that ran before once more (its receipt was dropped by a reorg)."""
        await self._r.xadd(self.stream, {"job": str(job_id)})

    async def next(self, consumer: str, *, block_ms: int = 2_000) -> Delivery | None:
        """A stale entry of a dead consumer first, otherwise a new one."""
        if not self._ready:
            await self.ensure_group()
        try:
            return await self._next(consumer, block_ms)
        except ResponseError as e:
            if "NOGROUP" not in str(e):
                raise
            self._ready = False  # stream or group deleted (e.g. Redis flushed): recreate on the next call
            return None

    async def _next(self, consumer: str, block_ms: int) -> Delivery | None:
        claimed: Any = await self._r.xautoclaim(
            self.stream, GROUP, consumer, min_idle_time=self.claim_idle_ms, start_id="0-0", count=1
        )
        entries = claimed[1] if claimed else []
        if not entries:
            got: Any = await self._r.xreadgroup(GROUP, consumer, {self.stream: ">"}, count=1, block=block_ms)
            if not got:
                return None
            entries = got[0][1]
        entry_id, fields = entries[0]
        eid = _s(entry_id)
        pending: Any = await self._r.xpending_range(self.stream, GROUP, min=eid, max=eid, count=1)
        times = int(pending[0]["times_delivered"]) if pending else 1
        return Delivery(eid, int(_s(fields[b"job"] if b"job" in fields else fields["job"])), times)

    async def touch(self, consumer: str, entry_id: str) -> None:
        """Job heartbeat: reset the entry's idle time so no other consumer takes it over."""
        await self._r.xclaim(
            self.stream, GROUP, consumer, min_idle_time=0, message_ids=[entry_id], justid=True
        )

    async def ack(self, entry_id: str) -> None:
        await self._r.xack(self.stream, GROUP, entry_id)

    async def heartbeat(self, consumer: str) -> None:
        await self._r.set(f"{self.ns}:hb:{consumer}", "1", ex=self._hb_ttl)

    async def consumers(self) -> list[str]:
        prefix = f"{self.ns}:hb:"
        return sorted([_s(k)[len(prefix) :] async for k in self._r.scan_iter(match=f"{prefix}*")])

    async def lag(self) -> int:
        """Entries delivered but not acknowledged plus entries never delivered."""
        groups: Any = await self._r.xinfo_groups(self.stream)
        for g in groups:
            if _s(g["name"]) == GROUP:
                return int(g.get("pending", 0)) + int(g.get("lag") or 0)
        return 0


def _s(v: object) -> str:
    return v.decode() if isinstance(v, bytes) else str(v)
