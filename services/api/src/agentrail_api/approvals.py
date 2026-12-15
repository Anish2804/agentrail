"""Payment approvals over HTTP (ADR-041): agents ask, an operator answers, Redis carries both.

An agent whose payment is above its mandate's `approval_above` submits an `ApprovalRequest` and waits for a
decision (`agentrail_agent.approvals.RedisApprover`). The operator lists pending requests and answers them:

    GET  /v1/approvals              pending requests (newest first)
    POST /v1/approvals/{id}         {"approved": true|false, "intentHash": "0x..."}

Both need `Authorization: Bearer <API_OPERATOR_TOKEN>`; without a configured token the routes are not mounted.

Rules that hold whatever the client does:
* a decision names the request's `intentHash` (payee, amount, asset, network, URL, account, signer, id): an
  answer given for one payment is never applied to another;
* a request is resolved once (Redis SET NX). The agent claims a timed-out request as denied with the same
  claim, so an approval that arrives late cannot turn a timeout into a payment;
* an approval only lets a payment through that the mandate and the on-chain session already allow: it is a
  brake below those limits, not a way around them.
"""

# no `from __future__ import annotations`: FastAPI must resolve Depends(operator), a local function

import hashlib
import hmac
import json
import time
from typing import Annotated, Final, Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel
from redis.asyncio import Redis

PREFIX: Final = "agentrail:approvals:"
PENDING: Final = PREFIX + "pending"  # ZSET id -> expires_at
KEEP_S: Final = 3_600  # how long resolved markers and decisions are kept


class _Wire(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, frozen=True, extra="forbid")


class ApprovalRequest(_Wire):
    id: str = Field(pattern=r"^[0-9a-f]{32}$")
    account: str
    signer: str
    url: str
    pay_to: str
    asset: str
    network: str
    amount: str = Field(pattern=r"^[0-9]{1,78}$")
    created_at: int
    expires_at: int
    intent_hash: str


class DecisionIn(_Wire):
    approved: bool
    intent_hash: str = Field(pattern=r"^0x[0-9a-f]{64}$")


class Decision(_Wire):
    approved: bool
    intent_hash: str
    by: str
    at: int


def intent_hash(
    *, ident: str, account: str, signer: str, url: str, pay_to: str, asset: str, network: str, amount: int
) -> str:
    """sha256 over the canonical JSON of everything the operator is approving."""
    fields = {
        "id": ident,
        "account": account.lower(),
        "signer": signer.lower(),
        "url": url,
        "payTo": pay_to.lower(),
        "asset": asset.lower(),
        "network": network,
        "amount": str(amount),
    }
    return (
        "0x" + hashlib.sha256(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    )


Resolution = Literal["ok", "not_found", "intent_mismatch", "already_resolved"]


class ApprovalStore:
    def __init__(self, redis: Redis) -> None:
        self._r = redis

    @staticmethod
    def _req(ident: str) -> str:
        return f"{PREFIX}req:{ident}"

    @staticmethod
    def _decision(ident: str) -> str:
        return f"{PREFIX}decision:{ident}"

    @staticmethod
    def _resolved(ident: str) -> str:
        return f"{PREFIX}resolved:{ident}"

    async def submit(self, req: ApprovalRequest) -> None:
        ttl = max(req.expires_at - int(time.time()), 1) + 60
        await self._r.set(self._req(req.id), req.model_dump_json(by_alias=True), ex=ttl)
        await self._r.zadd(PENDING, {req.id: req.expires_at})

    async def wait(self, ident: str, timeout_s: float) -> Decision | None:
        """The decision, or None when nobody answered in time (then the request is claimed as denied)."""
        try:
            got = await self._r.blpop([self._decision(ident)], timeout=timeout_s)
            if got is None:
                if await self._r.set(self._resolved(ident), "timeout", nx=True, ex=KEEP_S):
                    return None
                got = await self._r.blpop([self._decision(ident)], timeout=5)  # resolved meanwhile
                if got is None:
                    return None
            return Decision.model_validate_json(got[1])
        finally:
            await self._r.zrem(PENDING, ident)
            await self._r.delete(self._req(ident))

    async def pending(self, now: int | None = None) -> list[ApprovalRequest]:
        now = int(time.time()) if now is None else now
        await self._r.zremrangebyscore(PENDING, "-inf", now)
        ids = await self._r.zrevrangebyscore(PENDING, "+inf", now + 1)
        if not ids:
            return []
        raws = await self._r.mget([self._req(_s(i)) for i in ids if isinstance(i, (bytes, str))])
        return [ApprovalRequest.model_validate_json(r) for r in raws if r is not None]

    async def resolve(self, ident: str, decision: DecisionIn, by: str) -> Resolution:
        raw = await self._r.get(self._req(ident))
        if raw is None:
            return "already_resolved" if await self._r.exists(self._resolved(ident)) else "not_found"
        req = ApprovalRequest.model_validate_json(raw)
        if not hmac.compare_digest(req.intent_hash, decision.intent_hash):
            return "intent_mismatch"
        if not await self._r.set(
            self._resolved(ident), "approved" if decision.approved else "denied", nx=True, ex=KEEP_S
        ):
            return "already_resolved"
        d = Decision(approved=decision.approved, intent_hash=req.intent_hash, by=by, at=int(time.time()))
        await self._r.rpush(self._decision(ident), d.model_dump_json(by_alias=True))
        await self._r.expire(self._decision(ident), KEEP_S)
        await self._r.zrem(PENDING, ident)
        return "ok"


def _s(v: bytes | str) -> str:
    return v.decode() if isinstance(v, bytes) else v


_STATUS: Final = {"not_found": 404, "intent_mismatch": 409, "already_resolved": 409}


def approvals_router(store: ApprovalStore, operator_token: str) -> APIRouter:
    if len(operator_token) < 32:  # noqa: PLR2004
        raise ValueError("API_OPERATOR_TOKEN must be at least 32 characters")
    expected = f"Bearer {operator_token}".encode()

    def operator(authorization: Annotated[str | None, Header()] = None) -> str:
        if authorization is None or not hmac.compare_digest(authorization.encode(), expected):
            raise HTTPException(401, "operator token required")
        return "operator"

    router = APIRouter(prefix="/v1/approvals")

    @router.get("")
    async def list_pending(_: Annotated[str, Depends(operator)]) -> dict[str, object]:
        reqs = await store.pending()
        return {"pending": [r.model_dump(by_alias=True) for r in reqs]}

    @router.post("/{ident}")
    async def decide(
        ident: str, body: DecisionIn, by: Annotated[str, Depends(operator)]
    ) -> dict[str, object]:
        result = await store.resolve(ident, body, by)
        if result != "ok":
            raise HTTPException(_STATUS[result], result)
        return {"id": ident, "approved": body.approved}

    return router
