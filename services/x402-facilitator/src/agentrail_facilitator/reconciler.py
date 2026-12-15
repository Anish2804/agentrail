"""Reconciler: drives every unfinished payment to `settled` or `failed`, using the chain as the source of
truth.

Runs as one background loop per facilitator process; a Redis lock makes only one loop act at a time. For a row
untouched for `stuck_after_s`:

* `submitted`: a mined receipt of any of its transactions decides (success -> settled; revert -> nonce
  check). If none is mined: nonce already used -> settled (found via AuthorizationUsed); authorization
  expired -> failed; the node no longer knows the latest tx -> rebroadcast; otherwise replace it with +12.5%
  fees, same tx nonce.
* `settling` (crashed between claim and broadcast): nonce used -> settled; expired -> failed; else broadcast
  now.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Final

from redis.asyncio import Redis

from agentrail_facilitator.sender import BroadcastUncertainError, OnSigned, SendRejectedError, SentTx
from agentrail_facilitator.service import Facilitator
from agentrail_facilitator.store import PaymentRow
from agentrail_shared.evm import hex_to_bytes
from agentrail_shared.x402 import errors

log = logging.getLogger("agentrail.facilitator.reconciler")
MAX_ATTEMPTS: Final = 6
LOCK_PREFIX: Final = "agentrail:facilitator:reconciler:"


class Reconciler:
    def __init__(self, f: Facilitator, redis: Redis) -> None:
        self.f = f
        self.redis = redis

    async def run_forever(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("reconcile_tick_failed")
            await asyncio.sleep(self.f.settings.reconcile_interval_s)

    async def tick(self) -> int:
        # one active reconciler per network; facilitators of different chains may share Postgres and Redis
        network = self.f.settings.network
        lock = self.redis.lock(LOCK_PREFIX + network, timeout=120, blocking=False)
        if not await lock.acquire():
            return 0
        try:
            rows = await self.f.store.unfinished(network, self.f.settings.stuck_after_s)
            for row in rows:
                await self.reconcile(row)
            return len(rows)
        finally:
            await lock.release()

    def _record(self, row: PaymentRow) -> OnSigned:
        async def record(sent: SentTx) -> None:
            await self.f.store.mark_submitted(
                row.id, sent.hash, sent.nonce, sent.max_fee_per_gas, sent.max_priority_fee_per_gas
            )

        return record

    async def _done(self, row: PaymentRow | None, how: str) -> None:
        if row is not None:
            self.f.metrics.reconciled.inc({"outcome": row.status, "how": how})
            log.info("reconciled", extra={"payment": row.id, "status": row.status, "how": how})
            await self.f.events.publish(row)

    async def reconcile(self, row: PaymentRow) -> None:
        for h in reversed(row.tx_hashes):
            receipt = await self.f.rpc.receipt(h)
            if receipt is None:
                continue
            if receipt.status == 1:
                await self._done(await self.f.store.mark_settled(row.id, h, receipt.block_number), "receipt")
                return
        if await self.f.nonce_used(row):
            tx = await self.f.settled_elsewhere_tx(row)
            await self._done(await self.f.store.mark_settled(row.id, tx, None), "nonce_used")
            return
        if await self.f.chain.now() >= row.valid_before:
            await self._done(await self.f.store.mark_failed(row.id, errors.VALID_BEFORE), "expired")
            return
        if row.attempts >= MAX_ATTEMPTS:
            await self._done(await self.f.store.mark_failed(row.id, errors.INVALID_TX_STATE), "attempts")
            return
        data = hex_to_bytes(row.calldata)
        record = self._record(row)
        try:
            known = row.tx_hash is not None and await self.f.rpc.transaction(row.tx_hash) is not None
            if row.status == "submitted" and known and row.tx_nonce is not None:
                await self.f.sender.replace(
                    row.tx_to,
                    data,
                    nonce=row.tx_nonce,
                    prev_max_fee=row.max_fee_per_gas or 0,
                    prev_priority=row.max_priority_fee_per_gas or 0,
                    on_signed=record,
                )
                self.f.metrics.txs.inc({"kind": "replacement"})
            else:
                await self.f.sender.send(row.tx_to, data, record)
                self.f.metrics.txs.inc({"kind": "rebroadcast"})
        except SendRejectedError as e:
            log.warning("reconcile_send_rejected", extra={"payment": row.id, "reason": e.reason})
            if not await self.f.nonce_used(row):
                await self._done(await self.f.store.mark_failed(row.id, errors.INVALID_TX_STATE), "rejected")
        except BroadcastUncertainError:
            log.warning("reconcile_broadcast_uncertain", extra={"payment": row.id})
