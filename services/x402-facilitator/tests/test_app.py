"""HTTP layer: wire format, status codes, auth, rate limit, body cap, /payments, /health, /metrics."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy.ext.asyncio import AsyncEngine

from agentrail_facilitator.app import create_app

from .conftest import World, eip3009_request, new_payer, settings

pytestmark = pytest.mark.anyio


@pytest.fixture
async def client(world: World, engine: AsyncEngine) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(world.f, world.redis, engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c


def body(req: Any) -> dict[str, Any]:
    out: dict[str, Any] = req.wire()
    return out


async def test_supported_verify_settle_payments(world: World, client: httpx.AsyncClient) -> None:
    sup = (await client.get("/supported")).json()
    assert sup["kinds"][0]["scheme"] == "exact"
    p = new_payer()
    world.chain.balances[p.address.lower()] = 10**9
    req = eip3009_request(p)
    v = await client.post("/verify", json=body(req))
    assert v.status_code == 200
    assert v.json()["isValid"] is True
    assert v.json()["payer"] == p.address
    pid = v.json()["extra"]["paymentId"]
    s = await client.post("/settle", json=body(req))
    assert s.status_code == 200
    assert s.json() == {
        "success": True,
        "payer": p.address,
        "transaction": world.sender.sent[0][1].hash,
        "network": "eip155:31337",
        "amount": "10000",
    }
    got = (await client.get(f"/payments/{pid}")).json()
    assert (got["status"], got["transaction"], got["amount"]) == ("settled", s.json()["transaction"], "10000")
    assert "calldata" not in got
    assert (await client.get("/payments/0x" + "00" * 32)).status_code == 404
    assert (await client.get("/payments/nope")).status_code == 400
    metrics = (await client.get("/metrics")).text
    assert 'agentrail_x402_settle_total{result="success"} 1' in metrics
    assert 'agentrail_x402_payments{status="settled"} 1' in metrics


async def test_malformed_requests_are_400_in_x402_shape(client: httpx.AsyncClient) -> None:
    v = await client.post("/verify", content=b"{not json")
    assert (v.status_code, v.json()) == (400, {"isValid": False, "invalidReason": "invalid_payload"})
    s = await client.post("/settle", json={"x402Version": 2})
    assert s.status_code == 400
    assert s.json()["errorReason"] == "invalid_payload"
    assert s.json()["transaction"] == ""
    big = await client.post("/verify", content=b"x" * (64 * 1024 + 1))
    assert big.status_code == 413


async def test_invalid_payment_is_200_with_reason(world: World, client: httpx.AsyncClient) -> None:
    v = await client.post("/verify", json=body(eip3009_request(new_payer())))  # unfunded
    assert (v.status_code, v.json()["isValid"], v.json()["invalidReason"]) == (
        200,
        False,
        "insufficient_funds",
    )


async def test_bearer_auth_and_rate_limit(world: World, engine: AsyncEngine) -> None:
    world.f.settings.api_keys = "k1,k2"
    world.f.settings.requests_per_minute = 3
    app = create_app(world.f, world.redis, engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.post("/verify", json={})).status_code == 401
        assert (await c.post("/verify", json={}, headers={"authorization": "Bearer nope"})).status_code == 401
        assert (await c.get("/supported")).status_code == 200  # public
        codes = [
            (await c.post("/verify", json={}, headers={"authorization": "Bearer k2"})).status_code
            for _ in range(4)
        ]
        assert codes == [400, 400, 400, 429]


async def test_health(client: httpx.AsyncClient) -> None:
    h = await client.get("/health")
    assert h.status_code == 200
    assert json.loads(h.text) | {"signer": "x"} == {
        "ok": True,
        "network": "eip155:31337",
        "signer": "x",
        "signerBalanceWei": str(10**18),
        "postgres": True,
        "redis": True,
        "chain": True,
    }


async def test_payment_list_is_operator_only(world: World, engine: AsyncEngine) -> None:
    token = "t" * 32
    for _ in range(3):
        p = new_payer()
        world.chain.balances[p.address.lower()] = 10**9
        await world.f.settle(eip3009_request(p))

    async def get(path: str, sent: str | None) -> httpx.Response:
        app = create_app(world.f, world.redis, engine)
        headers = {} if sent is None else {"authorization": f"Bearer {sent}"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            return await c.get(path, headers=headers)

    assert (await get("/payments", token)).status_code == 404  # no token configured: no route
    world.f.settings = world.f.settings.model_copy(update={"operator_token": SecretStr(token)})
    for wrong in (None, "", "x" * 32):
        assert (await get("/payments", wrong)).status_code == 401
    rows = (await get("/payments?limit=2", token)).json()["payments"]
    assert len(rows) == 2
    assert rows[0]["createdAt"] >= rows[1]["createdAt"]
    assert "calldata" not in rows[0]
    assert (await get("/payments?limit=201", token)).status_code == 422
    with pytest.raises(ValidationError, match="32 characters"):
        settings(operator_token="short")  # noqa: S106
