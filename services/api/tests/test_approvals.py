"""Approvals store and operator routes (ADR-041) against real Redis (DB 13)."""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from agentrail_api.approvals import (
    ERC1271_MAGIC,
    MAX_SIGNATURE_BYTES,
    ApprovalRequest,
    ApprovalStore,
    DecisionIn,
    OwnerSignatures,
    approval_digest,
    approvals_router,
    intent_hash,
)
from agentrail_shared.evm import RpcError, abi_encode, selector

pytestmark = pytest.mark.anyio
REDIS_TEST_URL = os.environ.get("REDIS_URL", "redis://127.0.0.1:16380/0").rsplit("/", 1)[0] + "/13"
TOKEN = "t" * 40
AUTH = {"authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    r = Redis.from_url(REDIS_TEST_URL)
    try:
        await r.flushdb()
    except (OSError, ConnectionError, RedisConnectionError) as e:
        if os.environ.get("AGENTRAIL_REQUIRE_SERVICES") == "1":
            raise
        pytest.skip(f"Redis not available ({type(e).__name__})")
    yield r
    await r.aclose()


@pytest.fixture
async def client(redis: Redis) -> AsyncIterator[httpx.AsyncClient]:
    app = FastAPI()
    app.include_router(approvals_router(ApprovalStore(redis), TOKEN))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api") as c:
        yield c


def request(ident: str = "a" * 32, amount: int = 4_000, ttl: int = 60) -> ApprovalRequest:
    fields: dict[str, Any] = {
        "account": "0x" + "aa" * 20,
        "signer": "0x" + "bb" * 20,
        "url": "http://api.test/paid",
        "pay_to": "0x" + "dd" * 20,
        "asset": "0x" + "cc" * 20,
        "network": "eip155:31337",
    }
    now = int(time.time())
    return ApprovalRequest(
        id=ident,
        amount=str(amount),
        created_at=now,
        expires_at=now + ttl,
        intent_hash=intent_hash(ident=ident, amount=amount, **fields),
        **fields,
    )


def test_intent_hash_covers_every_field() -> None:
    base = {
        "ident": "a" * 32,
        "account": "0x" + "aa" * 20,
        "signer": "0x" + "bb" * 20,
        "url": "http://api.test/paid",
        "pay_to": "0x" + "dd" * 20,
        "asset": "0x" + "cc" * 20,
        "network": "eip155:31337",
        "amount": 1,
    }
    h = intent_hash(**base)  # type: ignore[arg-type]
    for k, v in [
        ("ident", "b" * 32),
        ("url", "http://api.test/other"),
        ("pay_to", "0x" + "ee" * 20),
        ("amount", 2),
        ("network", "eip155:84532"),
        ("account", "0x" + "ab" * 20),
    ]:
        assert intent_hash(**(base | {k: v})) != h, k  # type: ignore[arg-type]
    assert intent_hash(**(base | {"pay_to": ("0x" + "dd" * 20).upper().replace("0X", "0x")})) == h  # type: ignore[arg-type]


async def test_routes_need_the_operator_token(client: httpx.AsyncClient) -> None:
    assert (await client.get("/v1/approvals")).status_code == 401
    assert (await client.get("/v1/approvals", headers={"authorization": "Bearer wrong"})).status_code == 401
    r = await client.post(
        "/v1/approvals/" + "a" * 32, json={"approved": True, "intentHash": "0x" + "00" * 32}
    )
    assert r.status_code == 401
    assert (await client.get("/v1/approvals", headers=AUTH)).json() == {"pending": []}


def test_short_operator_token_is_refused() -> None:
    with pytest.raises(ValueError, match="at least 32"):
        approvals_router(ApprovalStore(Redis.from_url(REDIS_TEST_URL)), "short")  # never connects


async def test_operator_approves_the_exact_request(redis: Redis, client: httpx.AsyncClient) -> None:
    store = ApprovalStore(redis)
    req = request()
    await store.submit(req)
    pending = (await client.get("/v1/approvals", headers=AUTH)).json()["pending"]
    assert [p["id"] for p in pending] == [req.id]
    assert pending[0]["intentHash"] == req.intent_hash
    waiter = asyncio.create_task(store.wait(req.id, 5))
    wrong = await client.post(
        f"/v1/approvals/{req.id}", headers=AUTH, json={"approved": True, "intentHash": "0x" + "00" * 32}
    )
    assert (wrong.status_code, wrong.json()["detail"]) == (409, "intent_mismatch")
    ok = await client.post(
        f"/v1/approvals/{req.id}", headers=AUTH, json={"approved": True, "intentHash": req.intent_hash}
    )
    assert ok.status_code == 200
    d = await waiter
    assert d is not None
    assert (d.approved, d.intent_hash, d.by) == (True, req.intent_hash, "operator")
    again = await client.post(
        f"/v1/approvals/{req.id}", headers=AUTH, json={"approved": False, "intentHash": req.intent_hash}
    )
    assert (again.status_code, again.json()["detail"]) == (409, "already_resolved")
    assert (await client.get("/v1/approvals", headers=AUTH)).json() == {"pending": []}


async def test_unknown_request_is_404(client: httpx.AsyncClient) -> None:
    r = await client.post(
        "/v1/approvals/" + "f" * 32, headers=AUTH, json={"approved": True, "intentHash": "0x" + "00" * 32}
    )
    assert r.status_code == 404


async def test_timeout_is_a_denial_and_a_late_approval_cannot_flip_it(redis: Redis) -> None:
    store = ApprovalStore(redis)
    req = request()
    await store.submit(req)
    assert await store.wait(req.id, 0.2) is None
    late = await store.resolve(req.id, DecisionIn(approved=True, intent_hash=req.intent_hash), "operator")
    assert late == "already_resolved"


async def test_decision_racing_the_timeout_is_still_delivered(redis: Redis) -> None:
    store = ApprovalStore(redis)
    req = request()
    await store.submit(req)
    assert await store.resolve(req.id, DecisionIn(approved=False, intent_hash=req.intent_hash), "op") == "ok"
    d = await store.wait(req.id, 0.2)
    assert d is not None
    assert d.approved is False


async def test_expired_requests_are_not_listed(redis: Redis) -> None:
    store = ApprovalStore(redis)
    await store.submit(request("a" * 32, ttl=60))
    await store.submit(request("b" * 32, ttl=1))
    later = int(time.time()) + 5
    assert [r.id for r in await store.pending(later)] == ["a" * 32]


async def test_api_mounts_approvals_only_with_a_token(redis: Redis) -> None:
    from agentrail_api.main import ApiSettings, create_app  # noqa: PLC0415
    from agentrail_api.x402 import FacilitatorClient  # noqa: PLC0415

    def settings(token: str) -> ApiSettings:
        return ApiSettings(
            facilitator_url="http://fac",
            rpc_url="http://unused",
            chain_id=31337,
            asset="0x" + "cc" * 20,
            pay_to="0x" + "dd" * 20,
            redis_url=REDIS_TEST_URL,
            operator_token=token,
        )

    for token, status in (("", 404), (TOKEN, 200)):
        app = create_app(settings(token), redis, FacilitatorClient("http://fac", None), object())  # type: ignore[arg-type]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api") as c:
            assert (await c.get("/v1/approvals", headers=AUTH)).status_code == status
    assert TOKEN not in repr(settings(TOKEN))


# ------------------------------------------------------------------ owner-signed approvals (ADR-042)

SIG = "0x" + "ab" * 20 + "cd" * 300  # stands in for validator || WebAuthn assertion (checked by the verifier)


class Verifier:
    """Records what it was asked; accepts exactly SIG, or raises like a node that is down."""

    def __init__(self, *, down: bool = False) -> None:
        self.down = down
        self.calls: list[tuple[str, bytes, bytes]] = []

    async def __call__(self, account: str, digest: bytes, signature: bytes) -> bool:
        self.calls.append((account, digest, signature))
        if self.down:
            raise httpx.ConnectError("node down")
        return signature == bytes.fromhex(SIG[2:])


def owner_request(ident: str = "c" * 32) -> ApprovalRequest:
    return request(ident).model_copy(update={"approval_by": "owner"})


async def owner_client(redis: Redis, verifier: Verifier | None) -> httpx.AsyncClient:
    app = FastAPI()
    app.include_router(approvals_router(ApprovalStore(redis), TOKEN, verifier))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api")


async def test_owner_request_needs_a_valid_owner_signature(redis: Redis) -> None:
    store, verifier = ApprovalStore(redis), Verifier()
    req = owner_request()
    await store.submit(req)
    async with await owner_client(redis, verifier) as c:
        url = f"/v1/approvals/{req.id}"
        unsigned = await c.post(url, headers=AUTH, json={"approved": True, "intentHash": req.intent_hash})
        assert (unsigned.status_code, unsigned.json()["detail"]) == (400, "owner_signature_required")
        bad = await c.post(
            url,
            headers=AUTH,
            json={"approved": True, "intentHash": req.intent_hash, "signature": "0x" + "11" * 64},
        )
        assert (bad.status_code, bad.json()["detail"]) == (400, "invalid_owner_signature")
        assert [r.id for r in await store.pending()] == [req.id]  # refused answers do not use up the decision
        ok = await c.post(
            url, headers=AUTH, json={"approved": True, "intentHash": req.intent_hash, "signature": SIG}
        )
        assert ok.status_code == 200
    account, digest, _ = verifier.calls[-1]
    assert (account, digest) == (req.account, approval_digest(req.intent_hash, 31337, req.account))
    d = await store.wait(req.id, 1)
    assert d is not None
    assert (d.approved, d.by, d.signature) == (True, "owner", SIG)


async def test_owner_request_can_be_denied_without_a_signature(redis: Redis) -> None:
    store = ApprovalStore(redis)
    req = owner_request()
    await store.submit(req)
    async with await owner_client(redis, Verifier()) as c:
        r = await c.post(
            f"/v1/approvals/{req.id}", headers=AUTH, json={"approved": False, "intentHash": req.intent_hash}
        )
    assert r.status_code == 200
    d = await store.wait(req.id, 1)
    assert d is not None
    assert (d.approved, d.signature) == (False, None)


async def test_signature_check_failure_is_retryable(redis: Redis) -> None:
    store = ApprovalStore(redis)
    req = owner_request()
    await store.submit(req)
    body = {"approved": True, "intentHash": req.intent_hash, "signature": SIG}
    async with await owner_client(redis, Verifier(down=True)) as c:
        down = await c.post(f"/v1/approvals/{req.id}", headers=AUTH, json=body)
        assert (down.status_code, down.json()["detail"]) == (503, "signature_check_failed")
    async with await owner_client(redis, None) as c:
        off = await c.post(f"/v1/approvals/{req.id}", headers=AUTH, json=body)
        assert (off.status_code, off.json()["detail"]) == (400, "signature_verification_unavailable")
    assert [r.id for r in await store.pending()] == [req.id]


class FakeRpc:
    """eth_call answers for OwnerSignatures: ownerValidator() and isValidSignature(bytes32,bytes)."""

    def __init__(self, owner: str, answer: bytes | Exception) -> None:
        self.owner, self.answer = owner, answer
        self.calls: list[bytes] = []

    async def call(self, to: str, data: bytes, **_: object) -> bytes:
        self.calls.append(data)
        if data[:4] == selector("ownerValidator()"):
            return abi_encode(["address"], [self.owner])
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


OWNER_VALIDATOR = "0x" + "ab" * 20


@pytest.mark.parametrize(
    ("signature", "answer", "ok", "asked"),
    [
        (bytes.fromhex(SIG[2:]), ERC1271_MAGIC + bytes(28), True, True),
        (bytes.fromhex(SIG[2:]), bytes.fromhex("ffffffff") + bytes(28), False, True),
        (bytes.fromhex(SIG[2:]), RpcError(3, "execution reverted"), False, True),
        (bytes.fromhex("ee" * 20 + "cd" * 300), ERC1271_MAGIC + bytes(28), False, False),  # session validator
        (bytes.fromhex("ab" * 20), ERC1271_MAGIC + bytes(28), False, False),  # no assertion
        (bytes.fromhex("ab" * 20) + bytes(MAX_SIGNATURE_BYTES), ERC1271_MAGIC + bytes(28), False, False),
    ],
)
async def test_owner_signatures_ask_the_account(
    signature: bytes, answer: bytes | Exception, ok: bool, asked: bool
) -> None:
    rpc = FakeRpc(OWNER_VALIDATOR, answer)
    assert await OwnerSignatures(rpc).verify("0x" + "aa" * 20, b"\x01" * 32, signature) is ok  # type: ignore[arg-type]
    assert any(c[:4] == selector("isValidSignature(bytes32,bytes)") for c in rpc.calls) is asked
