"""Demo buyer (ADR-053, local Anvil only): the agent runtime's ComputeBuyer behind two HTTP calls.

The console's compute theater picks a provider and a text; mandate, session key and contracts decide the rest.

    python -m scripts.demo_buyer --mandate M --keystore K --rpc URL --bundler URL [--port 18060]

Env: AGENT_KEYSTORE_PASSWORD, AGENTRAIL_DEMO_TOKEN (bearer token of the console server), DEMO_CHEATER_KEY
(the cheating provider's throwaway key: slashing deactivates it, and it signs up again to repeat the demo).
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import os
import secrets
from pathlib import Path
from typing import Annotated, Any, Final, Literal

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from agentrail_agent.budget import SpendLedger
from agentrail_agent.compute import ComputeBuyer, ComputeMandate, ComputeRefusedError
from agentrail_agent.signer import SessionSigner
from agentrail_shared.compute import MarketplaceReader
from agentrail_shared.evm import Rpc, abi_decode, encode_call, hex_to_bytes
from agentrail_shared.userop import BundlerClient
from agentrail_worker.tx import TxSender

LOCAL_CHAIN: Final = 31337
KEPT: Final = 50


class Order(BaseModel):
    provider: Literal["honest", "cheater"]
    input: str = Field(min_length=1, max_length=500)


class Desk:
    """One purchase at a time, so a job id can be told before the purchase finishes."""

    def __init__(self, buyer: ComputeBuyer, rpc: Rpc, cheater_key: bytes) -> None:
        self.buyer, self._rpc = buyer, rpc
        self._market = MarketplaceReader(rpc, buyer.m.marketplace)
        self._cheater = TxSender(rpc, cheater_key, LOCAL_CHAIN)
        self.buys: dict[str, dict[str, Any]] = {}
        self._task: asyncio.Task[None] | None = None

    async def next_job(self) -> int:
        raw = await self._rpc.call(self.buyer.m.marketplace, encode_call("nextJobId()", [], []))
        return int(abi_decode(["uint256"], raw)[0])

    async def start(self, order: Order) -> dict[str, Any]:
        if self._task is not None and not self._task.done():
            raise HTTPException(409, "a purchase is running")
        ident = secrets.token_hex(8)
        entry: dict[str, Any] = {"id": ident, "state": "buying", "provider": order.provider}
        self.buys[ident] = entry
        for old in list(self.buys)[:-KEPT]:
            del self.buys[old]
        self._task = asyncio.create_task(self._buy(entry, order))
        return entry

    async def _buy(self, entry: dict[str, Any], order: Order) -> None:
        try:
            if order.provider == "cheater":
                provider = await self._market.provider(self._cheater.address)
                if not provider.active:
                    data = encode_call("setActive(bool)", ["bool"], [True])
                    await self._cheater.send(self.buyer.m.marketplace, data)
            entry["jobId"] = str(await self.next_job())
            result = await self.buyer.buy(order.provider, min(self.buyer.m.models), order.input.encode())
            entry |= {"state": "done", "jobId": str(result.job_id), "output": result.to_json()["output"]}
        except ComputeRefusedError as e:
            entry |= {"state": "refused", "error": str(e)}
        except Exception as e:  # shown to the viewer; the desk stays open
            entry |= {"state": "failed", "error": f"{type(e).__name__}: {e}"[:300]}


def create_app(desk: Desk, token: str) -> FastAPI:
    app = FastAPI(title="AgentRail demo buyer", docs_url=None, redoc_url=None, openapi_url=None)

    def console(authorization: Annotated[str, Header()] = "") -> None:
        if not hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
            raise HTTPException(401, "console token required")

    guarded = [Depends(console)]

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/v1/setup", dependencies=guarded)
    async def setup() -> dict[str, Any]:
        m = desk.buyer.m
        return {
            "marketplace": m.marketplace,
            "account": m.account,
            "model": min(m.models),
            "providers": {name: p.address for name, p in m.providers.items()},
        }

    @app.post("/v1/buys", dependencies=guarded)
    async def buy(order: Order) -> dict[str, Any]:
        return await desk.start(order)

    @app.get("/v1/buys/{ident}", dependencies=guarded)
    async def status(ident: str) -> dict[str, Any]:
        entry = desk.buys.get(ident)
        if entry is None:
            raise HTTPException(404, "unknown purchase")
        return entry

    return app


async def serve(a: argparse.Namespace) -> None:
    token = os.environ["AGENTRAIL_DEMO_TOKEN"]
    if len(token) < 32:  # noqa: PLR2004
        raise SystemExit("demo_buyer: AGENTRAIL_DEMO_TOKEN must have >= 32 characters")
    mandate = ComputeMandate.model_validate_json(Path(a.mandate).read_text())
    rpc = Rpc(a.rpc)
    if mandate.chain_id != LOCAL_CHAIN or await rpc.chain_id() != LOCAL_CHAIN:
        raise SystemExit("demo_buyer: local Anvil only")
    signer = SessionSigner.from_keystore(Path(a.keystore), os.environ["AGENT_KEYSTORE_PASSWORD"])
    bundler = BundlerClient(a.bundler, entry_point=mandate.entry_point)
    buyer = ComputeBuyer(mandate, signer, rpc, bundler, SpendLedger(None))
    await buyer.startup_check()
    desk = Desk(buyer, rpc, hex_to_bytes(os.environ["DEMO_CHEATER_KEY"]))
    config = uvicorn.Config(create_app(desk, token), host="127.0.0.1", port=a.port, log_level="warning")
    try:
        await uvicorn.Server(config).serve()
    finally:
        await buyer.aclose()
        await bundler.aclose()
        await rpc.aclose()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    p.add_argument("--mandate", required=True)
    p.add_argument("--keystore", required=True)
    p.add_argument("--rpc", required=True)
    p.add_argument("--bundler", required=True)
    p.add_argument("--port", type=int, default=18060)
    asyncio.run(serve(p.parse_args()))


if __name__ == "__main__":
    main()
