from __future__ import annotations

from collections.abc import AsyncIterator
from functools import partial
from typing import Any

import httpx
import pytest
from agent_testkit import build_rig


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def make_rig() -> AsyncIterator[Any]:
    clients: list[httpx.AsyncClient] = []
    yield partial(build_rig, clients)
    for c in clients:
        await c.aclose()
