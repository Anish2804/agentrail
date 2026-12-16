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
from agentrail_api.approvals import (
    ApprovalRequest,
    ApprovalStore,
    SignatureVerifier,
    approval_digest,
    intent_hash,
)
from agentrail_shared.evm import hex_to_bytes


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
    """Asks through the approvals store; approves only a decision bound to this exact payment.

    With `approval_by: "owner"` in the mandate, the decision must also carry the account owner's passkey
    signature over `approval_digest`, accepted by the account itself (ERC-1271 via its owner validator).
    """

    def __init__(
        self,
        store: ApprovalStore,
        mandate: Mandate,
        timeout_s: float = 300.0,
        verifier: SignatureVerifier | None = None,
    ) -> None:
        if mandate.approval_by == "owner" and verifier is None:
            raise ValueError("approval_by owner needs a signature verifier")
        self._store = store
        self._mandate = mandate
        self._verifier = verifier
        self.timeout_s = timeout_s

    async def decide(self, intent: PaymentIntent) -> bool:
        m = self._mandate
        ident = uuid.uuid4().hex
        now = int(time.time())
        digest = intent_hash(
            ident=ident,
            account=m.account,
            signer=m.signer,
            url=intent.url,
            pay_to=intent.pay_to,
            asset=intent.asset,
            network=intent.network,
            amount=intent.amount,
        )
        req = ApprovalRequest(
            id=ident,
            account=m.account,
            signer=m.signer,
            url=intent.url,
            pay_to=intent.pay_to,
            asset=intent.asset,
            network=intent.network,
            amount=str(intent.amount),
            created_at=now,
            expires_at=now + int(self.timeout_s),
            intent_hash=digest,
            approval_by=m.approval_by,
        )
        await self._store.submit(req)
        decision = await self._store.wait(ident, self.timeout_s)
        if decision is None or not decision.approved or not hmac.compare_digest(decision.intent_hash, digest):
            return False
        if m.approval_by == "operator":
            return True
        if decision.signature is None or self._verifier is None:
            return False
        try:
            return await self._verifier(
                m.account, approval_digest(digest, m.chain_id, m.account), hex_to_bytes(decision.signature)
            )
        except Exception:  # an approval that cannot be verified is no approval
            return False
