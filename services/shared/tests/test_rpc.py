from __future__ import annotations

import httpx
import pytest

from agentrail_shared import evm
from agentrail_shared.evm import Rpc

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def node(monkeypatch: pytest.MonkeyPatch, *statuses: int) -> tuple[Rpc, list[float]]:
    """A node that answers with these HTTP statuses, then 200; and the waits of the client."""
    waits: list[float] = []

    async def sleep(s: float) -> None:
        waits.append(s)

    monkeypatch.setattr(evm, "_sleep", sleep)
    left = list(statuses)

    def answer(_: httpx.Request) -> httpx.Response:
        if left:
            return httpx.Response(left.pop(0))
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "0x14a34"})

    return Rpc("http://node", client=httpx.AsyncClient(transport=httpx.MockTransport(answer))), waits


async def test_a_busy_node_is_asked_again(monkeypatch: pytest.MonkeyPatch) -> None:
    rpc, waits = node(monkeypatch, 429, 429)
    assert await rpc.chain_id() == 84532
    assert len(waits) == 2
    assert waits[1] > waits[0]


async def test_but_not_for_long(monkeypatch: pytest.MonkeyPatch) -> None:
    rpc, waits = node(monkeypatch, *[429] * 20)
    with pytest.raises(httpx.HTTPStatusError):
        await rpc.chain_id()
    assert sum(waits) < 5


async def test_other_errors_are_not_repeated(monkeypatch: pytest.MonkeyPatch) -> None:
    rpc, waits = node(monkeypatch, 500)  # it may have been processed
    with pytest.raises(httpx.HTTPStatusError):
        await rpc.chain_id()
    assert waits == []
