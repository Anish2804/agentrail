"""The x402 paywall middleware against a scripted facilitator (httpx MockTransport) and real Redis (DB 15)."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from agentrail_api.main import ApiSettings, create_app
from agentrail_api.x402 import FacilitatorClient
from agentrail_shared.x402.codec import (
    PAYMENT_REQUIRED,
    PAYMENT_RESPONSE,
    PAYMENT_SIGNATURE,
    decode_header,
    encode_header,
)
from agentrail_shared.x402.models import PaymentPayload, PaymentRequired, SettleResponse

pytestmark = pytest.mark.anyio
REDIS_TEST_URL = os.environ.get("REDIS_URL", "redis://127.0.0.1:16380/0").rsplit("/", 1)[0] + "/15"
ASSET = "0x5991A2dF15A8F6A256D3Ec51E99254Cd3fb576A9"
PAY_TO = "0x00655EA989254C13e93C5a1F74C4636b5B9926B5"
AUTH = {
    "from": "0x857b06519E91e3A54538791bDbb0E22373e36b66",
    "to": PAY_TO,
    "value": "1000",
    "validAfter": "1",
    "validBefore": "9999999999",
    "nonce": "0x" + "ab" * 32,
}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class FakeFacilitator:
    def __init__(self) -> None:
        self.verify_result: dict[str, Any] = {
            "isValid": True,
            "payer": AUTH["from"],
            "extra": {"paymentId": "0x" + "11" * 32},
        }
        self.settle_result: dict[str, Any] = {
            "success": True,
            "payer": AUTH["from"],
            "transaction": "0x" + "22" * 32,
            "network": "eip155:31337",
            "amount": "1000",
        }
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.settle_delay = 0.0

    async def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.calls.append((request.url.path, body))
        assert request.headers["authorization"] == "Bearer secret"
        if request.url.path == "/verify":
            return httpx.Response(200, json=self.verify_result)
        await asyncio.sleep(self.settle_delay)
        return httpx.Response(200, json=self.settle_result)


class FakeRpc:
    async def latest_block(self) -> dict[str, str]:
        return {"number": "0x10", "hash": "0x" + "33" * 32, "timestamp": "0x5"}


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
def fac() -> FakeFacilitator:
    return FakeFacilitator()


@pytest.fixture
async def client(redis: Redis, fac: FakeFacilitator) -> AsyncIterator[httpx.AsyncClient]:
    s = ApiSettings(
        facilitator_url="http://fac",
        rpc_url="http://unused",
        chain_id=31337,
        asset=ASSET,
        pay_to=PAY_TO,
        redis_url=REDIS_TEST_URL,
    )
    fhttp = httpx.AsyncClient(base_url="http://fac", transport=httpx.MockTransport(fac.handle))
    app: FastAPI = create_app(s, redis, FacilitatorClient("http://fac", "secret", fhttp), FakeRpc())  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api") as c:
        yield c


async def required(c: httpx.AsyncClient, path: str = "/v1/chain/block") -> PaymentRequired:
    r = await (c.post(path, json={"text": ""}) if path == "/v1/hash" else c.get(path))
    assert r.status_code == 402
    return decode_header(r.headers[PAYMENT_REQUIRED], PaymentRequired)


def pay_header(req: PaymentRequired, **accepted_over: Any) -> str:
    accepted = req.accepts[0].wire() | accepted_over
    payload = PaymentPayload.model_validate(
        {
            "x402Version": 2,
            "accepted": accepted,
            "payload": {"signature": "0x" + "01" * 65, "authorization": AUTH},
        }
    )
    return encode_header(payload)


async def test_free_routes_and_402_challenge(client: httpx.AsyncClient) -> None:
    assert (await client.get("/health")).json()["ok"] is True
    cat = (await client.get("/v1/catalog")).json()
    assert {r["path"] for r in cat["routes"]} == {"/v1/chain/block", "/v1/hash"}
    req = await required(client)
    a = req.accepts[0]
    assert (a.scheme, a.network, a.amount, a.asset, a.pay_to) == (
        "exact",
        "eip155:31337",
        "1000",
        ASSET,
        PAY_TO,
    )
    assert a.extra == {"name": "USDC", "version": "2"}
    assert req.resource.url == "http://127.0.0.1:18000/v1/chain/block"
    assert req.error == "PAYMENT-SIGNATURE header is required"


async def test_paid_call_verifies_runs_settles(client: httpx.AsyncClient, fac: FakeFacilitator) -> None:
    req = await required(client)
    r = await client.get("/v1/chain/block", headers={PAYMENT_SIGNATURE: pay_header(req)})
    assert r.status_code == 200
    assert r.json() == {"number": 16, "hash": "0x" + "33" * 32, "timestamp": 5}
    receipt = decode_header(r.headers[PAYMENT_RESPONSE], SettleResponse)
    assert (receipt.success, receipt.transaction) == (True, "0x" + "22" * 32)
    assert [p for p, _ in fac.calls] == ["/verify", "/settle"]
    sent_req = fac.calls[0][1]["paymentRequirements"]
    assert sent_req["amount"] == "1000"
    assert sent_req["payTo"] == PAY_TO  # the server's own requirements, not the client's copy


async def test_payment_reuse_is_refused(client: httpx.AsyncClient, fac: FakeFacilitator) -> None:
    req = await required(client)
    h = {PAYMENT_SIGNATURE: pay_header(req)}
    assert (await client.get("/v1/chain/block", headers=h)).status_code == 200
    again = await client.get("/v1/chain/block", headers=h)  # same paymentId, settled: lock kept
    assert again.status_code == 402
    assert decode_header(again.headers[PAYMENT_REQUIRED], PaymentRequired).error == (
        "invalid_exact_evm_payload_authorization_nonce_used"
    )


async def test_concurrent_duplicates_get_the_resource_once(
    client: httpx.AsyncClient, fac: FakeFacilitator
) -> None:
    fac.settle_delay = 0.2
    req = await required(client)
    h = {PAYMENT_SIGNATURE: pay_header(req)}
    results = await asyncio.gather(*(client.get("/v1/chain/block", headers=h) for _ in range(8)))
    assert sorted(r.status_code for r in results) == [200] + [402] * 7
    assert [p for p, _ in fac.calls].count("/settle") == 1


async def test_rejections(client: httpx.AsyncClient, fac: FakeFacilitator) -> None:
    req = await required(client)
    assert (await client.get("/v1/chain/block", headers={PAYMENT_SIGNATURE: "%%%"})).status_code == 400
    cheaper = await client.get("/v1/chain/block", headers={PAYMENT_SIGNATURE: pay_header(req, amount="1")})
    assert cheaper.status_code == 402
    assert (
        decode_header(cheaper.headers[PAYMENT_REQUIRED], PaymentRequired).error
        == "invalid_payment_requirements_mismatch"
    )
    assert fac.calls == []  # never reached the facilitator

    fac.verify_result = {"isValid": False, "invalidReason": "insufficient_funds"}
    r = await client.get("/v1/chain/block", headers={PAYMENT_SIGNATURE: pay_header(req)})
    assert r.status_code == 402
    assert decode_header(r.headers[PAYMENT_REQUIRED], PaymentRequired).error == "insufficient_funds"


async def test_settle_failure_is_402_with_payment_response_and_unlocks(
    client: httpx.AsyncClient, fac: FakeFacilitator, redis: Redis
) -> None:
    req = await required(client)
    fac.settle_result = {
        "success": False,
        "errorReason": "invalid_transaction_state",
        "transaction": "",
        "network": "eip155:31337",
    }
    r = await client.get("/v1/chain/block", headers={PAYMENT_SIGNATURE: pay_header(req)})
    assert r.status_code == 402
    assert r.content == b"{}"  # the resource is withheld
    assert (
        decode_header(r.headers[PAYMENT_RESPONSE], SettleResponse).error_reason == "invalid_transaction_state"
    )
    assert await redis.exists("agentrail:api:x402:payment:0x" + "11" * 32) == 0


async def test_handler_error_is_not_charged(client: httpx.AsyncClient, fac: FakeFacilitator) -> None:
    req = await required(client, "/v1/hash")
    r = await client.post("/v1/hash", json={"text": "x" * 5000}, headers={PAYMENT_SIGNATURE: pay_header(req)})
    assert r.status_code == 422
    assert [p for p, _ in fac.calls] == ["/verify"]
    ok = await client.post("/v1/hash", json={"text": "abc"}, headers={PAYMENT_SIGNATURE: pay_header(req)})
    assert ok.status_code == 200
    assert ok.json()["sha256"] == "0xba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert ok.json()["keccak256"] == "0x4e03657aea45a94fc7d47ba826c8d667c0d1e6e33a64a036ec44f58fa12d6c45"


async def test_permit2_only_when_offered(
    redis: Redis, fac: FakeFacilitator, client: httpx.AsyncClient
) -> None:
    # default (eip3009 only): a payment claiming permit2 never reaches the facilitator
    req = await required(client)
    assert len(req.accepts) == 1
    extra = {"name": "USDC", "version": "2", "assetTransferMethod": "permit2"}
    r = await client.get("/v1/chain/block", headers={PAYMENT_SIGNATURE: pay_header(req, extra=extra)})
    assert r.status_code == 402
    assert fac.calls == []

    s = ApiSettings(
        facilitator_url="http://fac",
        rpc_url="http://unused",
        chain_id=31337,
        asset=ASSET,
        pay_to=PAY_TO,
        redis_url=REDIS_TEST_URL,
        transfer_methods="eip3009,permit2",
    )
    fhttp = httpx.AsyncClient(base_url="http://fac", transport=httpx.MockTransport(fac.handle))
    app = create_app(s, redis, FacilitatorClient("http://fac", "secret", fhttp), FakeRpc())  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api") as c:
        both = await required(c)
        methods = [(a.extra or {}).get("assetTransferMethod", "eip3009") for a in both.accepts]
        assert methods == ["eip3009", "permit2"]
        p2 = PaymentRequired.model_validate(both.wire() | {"accepts": [both.accepts[1].wire()]})
        ok = await c.get("/v1/chain/block", headers={PAYMENT_SIGNATURE: pay_header(p2)})
        assert ok.status_code == 200
        sent = fac.calls[0][1]["paymentRequirements"]
        assert sent["extra"]["assetTransferMethod"] == "permit2"  # the server's own permit2 requirement


def test_transfer_methods_validated() -> None:
    with pytest.raises(ValueError, match="API_TRANSFER_METHODS"):
        ApiSettings(
            facilitator_url="http://fac",
            rpc_url="http://unused",
            chain_id=31337,
            asset=ASSET,
            pay_to=PAY_TO,
            redis_url=REDIS_TEST_URL,
            transfer_methods="eip3009,erc7710",
        )
