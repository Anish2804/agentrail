"""Demo paid API (Phase 4): real responses behind x402. `python -m agentrail_api.main`.

Free: GET /health, GET /v1/catalog. Operator (bearer token, only with API_OPERATOR_TOKEN): /v1/approvals
(agentrail_api.approvals, ADR-041). Paid (USDC base units, see PRICES): GET /v1/chain/block (the chain's
latest block, read live), POST /v1/hash (sha256 + keccak256 of up to 4 KiB of text).
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Final

import uvicorn
from fastapi import FastAPI
from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from redis.asyncio import Redis

from agentrail_api.approvals import ApprovalStore, OwnerSignatures, approvals_router
from agentrail_api.x402 import FacilitatorClient, PaywallConfig, Price, require_x402_payment
from agentrail_shared.evm import Rpc, checksum, keccak, to_hex

PRICES: Final = {
    ("GET", "/v1/chain/block"): Price(
        1_000, "Latest block of the settlement chain (number, hash, timestamp)"
    ),
    ("POST", "/v1/hash"): Price(500, "sha256 and keccak256 of the posted text"),
}


class ApiSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="API_", extra="ignore")

    facilitator_url: str
    facilitator_api_key: str = ""
    rpc_url: str
    chain_id: int
    asset: str
    asset_name: str = "USDC"
    asset_version: str = "2"
    pay_to: str
    redis_url: str
    public_base_url: str = "http://127.0.0.1:18000"
    transfer_methods: str = Field(default="eip3009", description="comma-separated: eip3009, permit2")
    operator_token: str = Field(default="", repr=False)  # enables /v1/approvals when set (>= 32 chars)
    host: str = "127.0.0.1"
    port: int = Field(default=18000, ge=1, le=65535)

    @field_validator("chain_id")
    @classmethod
    def _testnet_only(cls, v: int) -> int:
        if v not in (31337, 84532):
            raise ValueError("API_CHAIN_ID must be 31337 (Anvil) or 84532 (Base Sepolia)")
        return v

    @field_validator("transfer_methods")
    @classmethod
    def _methods(cls, v: str) -> str:
        methods = [m.strip() for m in v.split(",") if m.strip()]
        if not methods or any(m not in ("eip3009", "permit2") for m in methods):
            raise ValueError("API_TRANSFER_METHODS: comma-separated eip3009 / permit2")
        return v

    @field_validator("asset", "pay_to")
    @classmethod
    def _address(cls, v: str) -> str:
        return checksum(v)


class HashIn(BaseModel):
    text: str = Field(max_length=4096)


def create_app(s: ApiSettings, redis: Redis, facilitator: FacilitatorClient, rpc: Rpc) -> FastAPI:
    app = FastAPI(title="AgentRail demo paid API", docs_url=None, redoc_url=None, openapi_url=None)
    cfg = PaywallConfig(
        network=f"eip155:{s.chain_id}",
        asset=s.asset,
        asset_name=s.asset_name,
        asset_version=s.asset_version,
        pay_to=s.pay_to,
        public_base_url=s.public_base_url,
        transfer_methods=tuple(m.strip() for m in s.transfer_methods.split(",") if m.strip()),
    )
    require_x402_payment(app, PRICES, cfg, facilitator, redis)
    if s.operator_token:
        app.include_router(
            approvals_router(ApprovalStore(redis), s.operator_token, OwnerSignatures(rpc).verify)
        )

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"ok": True, "network": cfg.network, "payTo": cfg.pay_to}

    @app.get("/v1/catalog")
    async def catalog() -> dict[str, Any]:
        return {
            "network": cfg.network,
            "asset": cfg.asset,
            "payTo": cfg.pay_to,
            "routes": [
                {"method": m, "path": p, "amount": str(price.amount), "description": price.description}
                for (m, p), price in PRICES.items()
            ],
        }

    @app.get("/v1/chain/block")
    async def chain_block() -> dict[str, Any]:
        b = await rpc.latest_block()
        return {"number": int(b["number"], 16), "hash": b["hash"], "timestamp": int(b["timestamp"], 16)}

    @app.post("/v1/hash")
    async def hash_text(body: HashIn) -> dict[str, str]:
        raw = body.text.encode()
        return {"sha256": "0x" + hashlib.sha256(raw).hexdigest(), "keccak256": to_hex(keccak(raw))}

    return app


def build(s: ApiSettings) -> FastAPI:
    redis = Redis.from_url(s.redis_url)
    rpc = Rpc(s.rpc_url)
    facilitator = FacilitatorClient(s.facilitator_url, s.facilitator_api_key or None)
    app = create_app(s, redis, facilitator, rpc)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await facilitator.aclose()
            await rpc.aclose()
            await redis.aclose()

    app.router.lifespan_context = lifespan
    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # it logs URLs, and an RPC URL can hold an API key
    # every field comes from the environment (API_*)
    s = ApiSettings()  # type: ignore[call-arg]
    uvicorn.run(build(s), host=s.host, port=s.port, log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
