"""Human approval for payments above the mandate's `approval_above` threshold (ADR-039, ADR-041).

An approver answers one question: may this exact payment (payee, amount, asset, URL) go ahead? Silence is a
no: a request that is not answered within the timeout is denied. The LLM cannot approve anything.

* `DenyAll`: the default; nothing above the threshold is paid.
* `QueueApprover`: in-process queue (tests, embedding).
* `RedisApprover`: the request goes to the approvals store the API serves to operators (`/v1/approvals`); the
  decision must name the request's intent hash, and a timeout is claimed as a denial so a late approval
  cannot pay.
"""

from __future__ import annotations

import asyncio
import hmac
import itertools
import time
import uuid
from dataclasses import dataclass
from typing import Protocol

from agentrail_agent.mandate import Mandate, PaymentIntent
from agentrail_api.approvals import ApprovalRequest, ApprovalStore, intent_hash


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


class RedisApprover:
    """Asks the operator through the approvals store; approves only a decision bound to this exact payment."""

    def __init__(self, store: ApprovalStore, mandate: Mandate, timeout_s: float = 300.0) -> None:
        self._store = store
        self._mandate = mandate
        self.timeout_s = timeout_s

    async def decide(self, intent: PaymentIntent) -> bool:
        m = self._mandate
        ident = uuid.uuid4().hex
        now = int(time.time())
        fields = {
            "account": m.account,
            "signer": m.signer,
            "url": intent.url,
            "pay_to": intent.pay_to,
            "asset": intent.asset,
            "network": intent.network,
        }
        digest = intent_hash(ident=ident, amount=intent.amount, **fields)
        req = ApprovalRequest(
            id=ident,
            amount=str(intent.amount),
            created_at=now,
            expires_at=now + int(self.timeout_s),
            intent_hash=digest,
            **fields,
        )
        await self._store.submit(req)
        decision = await self._store.wait(ident, self.timeout_s)
        return (
            decision is not None and decision.approved and hmac.compare_digest(decision.intent_hash, digest)
        )
