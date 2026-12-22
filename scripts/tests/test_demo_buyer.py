"""The demo buyer sells nothing and decides nothing: token, one purchase at a time, outcomes as they are."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agentrail_agent.compute import ComputeRefusedError
from scripts.demo_buyer import Desk, create_app

pytestmark = pytest.mark.anyio

TOKEN = "t" * 32
AUTH = {"authorization": f"Bearer {TOKEN}"}
KEY = b"\x11" * 32
MARKET = "0x" + "22" * 20


class Buyer:
    def __init__(self) -> None:
        provider = SimpleNamespace(address="0x" + "33" * 20)
        self.m = SimpleNamespace(
            marketplace=MARKET,
            account="0x" + "44" * 20,
            models=frozenset({"m@1"}),
            providers={"honest": provider, "cheater": provider},
        )
        self.gate = asyncio.Event()
        self.error: Exception | None = None
        self.bought: list[tuple[str, str, bytes]] = []

    async def buy(self, provider: str, model: str, data: bytes) -> Any:
        self.bought.append((provider, model, data))
        await self.gate.wait()
        if self.error is not None:
            raise self.error
        return SimpleNamespace(job_id=7, to_json=lambda: {"output": "positive"})


class FakeRpc:
    async def call(self, _to: str, _data: bytes) -> bytes:
        return (7).to_bytes(32)


@pytest.fixture
def desk() -> Desk:
    d = Desk(Buyer(), FakeRpc(), KEY)  # type: ignore[arg-type]
    d._market = SimpleNamespace(provider=lambda _a: _provider(active=False))  # type: ignore[assignment]
    d._cheater = Sender()  # type: ignore[assignment]
    return d


async def _provider(*, active: bool) -> Any:
    return SimpleNamespace(active=active)


class Sender:
    address = "0x" + "33" * 20

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, to: str, _data: bytes) -> None:
        self.sent.append(to)


def client(desk: Desk) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(create_app(desk, TOKEN)), base_url="http://demo")


async def finish(c: httpx.AsyncClient, desk: Desk, ident: str) -> dict[str, Any]:
    desk.buyer.gate.set()  # type: ignore[attr-defined]
    for _ in range(50):
        await asyncio.sleep(0)
        out: dict[str, Any] = (await c.get(f"/v1/buys/{ident}", headers=AUTH)).json()
        if out["state"] != "buying":
            return out
    raise AssertionError("still buying")


async def test_needs_the_console_token(desk: Desk) -> None:
    async with client(desk) as c:
        assert (await c.get("/health")).status_code == 200
        for headers in ({}, {"authorization": "Bearer nope"}):
            assert (await c.get("/v1/setup", headers=headers)).status_code == 401
            r = await c.post("/v1/buys", json={"provider": "honest", "input": "x"}, headers=headers)
            assert r.status_code == 401
        assert (await c.get("/v1/setup", headers=AUTH)).json()["model"] == "m@1"
    assert desk.buyer.bought == []  # type: ignore[attr-defined]


async def test_one_purchase_at_a_time_and_its_job_is_known_early(desk: Desk) -> None:
    async with client(desk) as c:
        first = (await c.post("/v1/buys", json={"provider": "honest", "input": "hi"}, headers=AUTH)).json()
        again = await c.post("/v1/buys", json={"provider": "honest", "input": "hi"}, headers=AUTH)
        assert again.status_code == 409
        for _ in range(5):
            await asyncio.sleep(0)
        early = (await c.get(f"/v1/buys/{first['id']}", headers=AUTH)).json()
        assert (early["state"], early["jobId"]) == ("buying", "7")
        done = await finish(c, desk, first["id"])
        assert (done["state"], done["output"]) == ("done", "positive")
    assert desk._cheater.sent == []  # type: ignore[attr-defined]


async def test_a_slashed_cheater_signs_up_again(desk: Desk) -> None:
    async with client(desk) as c:
        first = (await c.post("/v1/buys", json={"provider": "cheater", "input": "hi"}, headers=AUTH)).json()
        await finish(c, desk, first["id"])
    assert desk._cheater.sent == [MARKET]  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("error", "state"), [(ComputeRefusedError("daily_limit"), "refused"), (RuntimeError("boom"), "failed")]
)
async def test_a_failed_purchase_is_not_a_result(desk: Desk, error: Exception, state: str) -> None:
    desk.buyer.error = error  # type: ignore[attr-defined]
    async with client(desk) as c:
        first = (await c.post("/v1/buys", json={"provider": "honest", "input": "hi"}, headers=AUTH)).json()
        out = await finish(c, desk, first["id"])
    assert out["state"] == state
    assert "output" not in out


@pytest.mark.parametrize("body", [{"provider": "other", "input": "x"}, {"provider": "honest", "input": ""}])
async def test_only_known_orders(desk: Desk, body: dict[str, str]) -> None:
    async with client(desk) as c:
        assert (await c.post("/v1/buys", json=body, headers=AUTH)).status_code == 422
