"""Payment events over Redis pub/sub: terminal transitions are published on `agentrail:x402:payment:<id>` (for
waiting duplicate requests) and `agentrail:x402:payments` (for any listener, e.g. the console later)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Final

from redis.asyncio import Redis

from agentrail_facilitator.store import PaymentRow

ALL: Final = "agentrail:x402:payments"


def channel(payment_id: str) -> str:
    return f"agentrail:x402:payment:{payment_id}"


class Events:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def publish(self, row: PaymentRow) -> None:
        msg = json.dumps(
            {"id": row.id, "status": row.status, "transaction": row.tx_hash, "error": row.error_reason}
        )
        await self._redis.publish(channel(row.id), msg)
        await self._redis.publish(ALL, msg)

    async def wait(
        self, payment_id: str, load: Callable[[], Awaitable[PaymentRow | None]], timeout_s: float
    ) -> PaymentRow | None:
        """Wait until the payment is terminal or `timeout_s` passes. Subscribes before re-reading the row,
        so a transition between the caller's read and the subscription is not missed; also polls as a
        fallback."""
        pubsub = self._redis.pubsub()
        await pubsub.subscribe(channel(payment_id))
        try:
            deadline = asyncio.get_running_loop().time() + timeout_s
            while True:
                row = await load()
                if row is None or row.terminal:
                    return row
                left = deadline - asyncio.get_running_loop().time()
                if left <= 0:
                    return row
                await pubsub.get_message(ignore_subscribe_messages=True, timeout=min(left, 1.0))
        finally:
            await pubsub.unsubscribe()
            await pubsub.aclose()
