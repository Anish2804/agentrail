"""Approvals store and operator routes (ADR-041) against real Redis (DB 13)."""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from agentrail_api.approvals import (
    ApprovalRequest,
    ApprovalStore,
    DecisionIn,
    approvals_router,
    intent_hash,
)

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
    fields = {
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
