"""Payment approvals over HTTP (ADR-041): agents ask, an operator answers, Redis carries both.

An agent whose payment is above its mandate's `approval_above` submits an `ApprovalRequest` and waits for a
decision (`agentrail_agent.approvals.RedisApprover`). The operator lists pending requests and answers them:

    GET  /v1/approvals              pending requests (newest first)
    POST /v1/approvals/{id}         {"approved": true|false, "intentHash": "0x...", "signature": "0x..."?}

Both need `Authorization: Bearer <API_OPERATOR_TOKEN>`; without a configured token the routes are not mounted.

Rules that hold whatever the client does:
* a decision names the request's `intentHash` (payee, amount, asset, network, URL, account, signer, id): an
  answer given for one payment is never applied to another;
* a request is resolved once (Redis SET NX). The agent claims a timed-out request as denied with the same
  claim, so an approval that arrives late cannot turn a timeout into a payment;
* an approval only lets a payment through that the mandate and the on-chain session already allow: it is a
  brake below those limits, not a way around them.

Owner-signed approvals (ADR-042): when the agent's mandate says `approval_by: "owner"`, an approval
counts only with the account owner's passkey signature over `approval_digest` (EIP-712
`PaymentApproval(bytes32 intentHash)`, domain "AgentRail Approvals" / chain / account). The account itself
checks it: the signature must name the account's owner validator, and `account.isValidSignature(digest,
signature)` must return the ERC-1271 magic value (the validator wraps the digest in its account-bound
`replaySafeHash`; a paused account answers invalid). The API checks before it resolves the request, so a
bad signature does not use up the one decision; the agent checks again, and its check is the one that
counts. A denial never needs a signature.
"""

# no `from __future__ import annotations`: FastAPI must resolve Depends(operator), a local function

import hashlib
import hmac
import json
import re
import time
from collections.abc import Awaitable, Callable
from typing import Annotated, Final, Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel
from redis.asyncio import Redis

from agentrail_shared.evm import Rpc, RpcError, abi_decode, abi_encode, encode_call, hex_to_bytes, keccak

PREFIX: Final = "agentrail:approvals:"
PENDING: Final = PREFIX + "pending"  # ZSET id -> expires_at
KEEP_S: Final = 3_600  # how long resolved markers and decisions are kept
MAX_SIGNATURE_BYTES: Final = (
    2_048  # validator prefix + WebAuthn assertion (authenticatorData + clientDataJSON)
)
ERC1271_MAGIC: Final = bytes.fromhex("1626ba7e")
_DOMAIN_TYPEHASH: Final = keccak(
    b"EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"
)
_APPROVAL_TYPEHASH: Final = keccak(b"PaymentApproval(bytes32 intentHash)")
_NAME_HASH: Final = keccak(b"AgentRail Approvals")
_VERSION_HASH: Final = keccak(b"1")

ApprovalBy = Literal["operator", "owner"]
# (account, digest, signature) -> the account accepts the signature as its owner's
SignatureVerifier = Callable[[str, bytes, bytes], Awaitable[bool]]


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
    approval_by: ApprovalBy = (
        "operator"  # what the agent will accept: an operator's word or the owner's passkey
    )


class DecisionIn(_Wire):
    approved: bool
    intent_hash: str = Field(pattern=r"^0x[0-9a-f]{64}$")
    signature: str | None = Field(default=None, pattern=rf"^0x[0-9a-fA-F]{{42,{2 * MAX_SIGNATURE_BYTES}}}$")


class Decision(_Wire):
    approved: bool
    intent_hash: str
    by: str
    at: int
    signature: str | None = None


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


def approval_digest(intent_hash: str, chain_id: int, account: str) -> bytes:
    """EIP-712 digest of `PaymentApproval(intentHash)` (domain: AgentRail Approvals, v1, chainId, account)."""
    domain = keccak(
        abi_encode(
            ["bytes32", "bytes32", "bytes32", "uint256", "address"],
            [_DOMAIN_TYPEHASH, _NAME_HASH, _VERSION_HASH, chain_id, account],
        )
    )
    struct = keccak(abi_encode(["bytes32", "bytes32"], [_APPROVAL_TYPEHASH, hex_to_bytes(intent_hash)]))
    return keccak(b"\x19\x01" + domain + struct)


def chain_id_of(network: str) -> int:
    m = re.fullmatch(r"eip155:([0-9]{1,20})", network)
    if m is None:
        raise ValueError(f"not an EVM network: {network}")
    return int(m.group(1))


class OwnerSignatures:
    """Asks the account whether a signature is its owner's (ERC-1271 through the owner validator, read-only).

    Returns False for any signature the account does not accept; raises on transport failures (the API answers
    503, the agent denies).
    """

    def __init__(self, rpc: Rpc) -> None:
        self._rpc = rpc

    async def verify(self, account: str, digest: bytes, signature: bytes) -> bool:
        if not 20 < len(signature) <= MAX_SIGNATURE_BYTES:  # noqa: PLR2004
            return False
        try:
            (owner,) = abi_decode(
                ["address"], await self._rpc.call(account, encode_call("ownerValidator()", [], []))
            )
            if bytes.fromhex(str(owner)[2:]) != signature[:20]:  # the session validator must not approve
                return False
            out = await self._rpc.call(
                account,
                encode_call("isValidSignature(bytes32,bytes)", ["bytes32", "bytes"], [digest, signature]),
            )
        except RpcError:  # reverted (not an AgentRail account, no code): not the owner
            return False
        return out[:4] == ERC1271_MAGIC and len(out) == 32  # noqa: PLR2004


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

    async def get(self, ident: str) -> ApprovalRequest | None:
        raw = await self._r.get(self._req(ident))
        return None if raw is None else ApprovalRequest.model_validate_json(raw)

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
        d = Decision(
            approved=decision.approved,
            intent_hash=req.intent_hash,
            by=by,
            at=int(time.time()),
            signature=decision.signature if decision.approved else None,
        )
        await self._r.rpush(self._decision(ident), d.model_dump_json(by_alias=True))
        await self._r.expire(self._decision(ident), KEEP_S)
        await self._r.zrem(PENDING, ident)
        return "ok"


def _s(v: bytes | str) -> str:
    return v.decode() if isinstance(v, bytes) else v


_STATUS: Final = {"not_found": 404, "intent_mismatch": 409, "already_resolved": 409}


def approvals_router(
    store: ApprovalStore, operator_token: str, verifier: SignatureVerifier | None = None
) -> APIRouter:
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
        if body.approved:
            await _check_signature(store, verifier, ident, body)
        result = await store.resolve(ident, body, "owner" if body.approved and body.signature else by)
        if result != "ok":
            raise HTTPException(_STATUS[result], result)
        return {"id": ident, "approved": body.approved}

    return router


async def _check_signature(
    store: ApprovalStore, verifier: SignatureVerifier | None, ident: str, body: DecisionIn
) -> None:
    """Refuse an approval the agent would not accept, before it uses up the request's one decision."""
    req = await store.get(ident)
    if req is None:
        return  # resolve() answers not_found / already_resolved
    if body.signature is None:
        if req.approval_by == "owner":
            raise HTTPException(400, "owner_signature_required")
        return
    if verifier is None:
        raise HTTPException(400, "signature_verification_unavailable")
    if not hmac.compare_digest(req.intent_hash, body.intent_hash):
        return  # resolve() answers intent_mismatch
    digest = approval_digest(req.intent_hash, chain_id_of(req.network), req.account)
    try:
        ok = await verifier(req.account, digest, hex_to_bytes(body.signature))
    except Exception as e:  # transport failure: retryable, nothing resolved
        raise HTTPException(503, "signature_check_failed") from e
    if not ok:
        raise HTTPException(400, "invalid_owner_signature")
