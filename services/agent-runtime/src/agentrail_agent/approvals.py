"""Human approval for payments above the mandate's `approval_above` threshold (ADR-039).

An approver answers one question: may this exact payment (payee, amount, asset, URL) go ahead? Silence is a
no: a request that is not answered within the timeout is denied. The LLM cannot approve anything.
"""

from __future__ import annotations

import asyncio
import itertools
from dataclasses import dataclass
from typing import Protocol

from agentrail_agent.mandate import PaymentIntent


class Approver(Protocol):
    async def decide(self, intent: PaymentIntent) -> bool: ...


class DenyAll:
    """Default: nothing above the threshold is paid."""

    async def decide(self, intent: PaymentIntent) -> bool:
        return False


@dataclass
class Pending:
    id: int
    intent: PaymentIntent
    future: asyncio.Future[bool]


class QueueApprover:
    """Requests wait for a person (console, UI, chat) to resolve them; unanswered ones are denied."""

    def __init__(self, timeout_s: float = 300.0) -> None:
        self.timeout_s = timeout_s
        self._ids = itertools.count(1)
        self._pending: dict[int, Pending] = {}

    def pending(self) -> list[Pending]:
        return list(self._pending.values())

    def resolve(self, ident: int, approved: bool) -> bool:
        p = self._pending.get(ident)
        if p is None or p.future.done():
            return False
        p.future.set_result(approved)
        return True

    async def decide(self, intent: PaymentIntent) -> bool:
        p = Pending(next(self._ids), intent, asyncio.get_running_loop().create_future())
        self._pending[p.id] = p
        try:
            return await asyncio.wait_for(p.future, self.timeout_s)
        except TimeoutError:
            return False
        finally:
            self._pending.pop(p.id, None)
