"""Entry point: `python -m agentrail_facilitator.main`. Wires settings, chain, Postgres, Redis, sender,
reconciler."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import create_async_engine

from agentrail_facilitator.app import create_app
from agentrail_facilitator.chain import RpcChain
from agentrail_facilitator.config import Settings
from agentrail_facilitator.events import Events
from agentrail_facilitator.reconciler import Reconciler
from agentrail_facilitator.sender import TxSender
from agentrail_facilitator.service import Facilitator, Metrics
from agentrail_facilitator.store import Store
from agentrail_shared.evm import Rpc
from agentrail_shared.metrics import Registry

_STD = set(vars(logging.makeLogRecord({})))


class JsonFormatter(logging.Formatter):
    """One JSON object per line; `extra=` fields included. Callers never pass payloads, signatures or keys."""

    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, object] = {
            "ts": round(record.created, 3),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
        }
        out |= {k: v for k, v in vars(record).items() if k not in _STD and not k.startswith("_")}
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info).splitlines()[-1][:300]
        return json.dumps(out, default=str)


def build(settings: Settings) -> FastAPI:
    rpc = Rpc(settings.rpc_url)
    redis = Redis.from_url(settings.redis_url)
    engine = create_async_engine(settings.database_url, pool_size=5, max_overflow=5)
    sender = TxSender(
        rpc,
        settings.private_key.get_secret_value(),
        settings.chain_id,
        redis,
        max_gas=settings.max_gas,
        max_fee_per_gas=settings.max_fee_per_gas_wei,
    )
    chain = RpcChain(rpc, settings.chain_id, sender.address)
    f = Facilitator(
        settings,
        chain,
        rpc=rpc,
        store=Store(engine),
        sender=sender,
        events=Events(redis),
        metrics=Metrics(Registry()),
    )
    app = create_app(f, redis, engine)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if await rpc.chain_id() != settings.chain_id:
            raise SystemExit(f"RPC chain id differs from FACILITATOR_CHAIN_ID={settings.chain_id}")
        task = asyncio.create_task(Reconciler(f, redis).run_forever())
        logging.getLogger("agentrail.facilitator").info(
            "started",
            extra={"network": settings.network, "signer": sender.address, "assets": len(settings.assets)},
        )
        try:
            yield
        finally:
            task.cancel()
            await rpc.aclose()
            await redis.aclose()
            await engine.dispose()

    app.router.lifespan_context = lifespan
    return app


def main() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    logging.getLogger("httpx").setLevel(logging.WARNING)  # it logs URLs, and an RPC URL can hold an API key
    # every field comes from the environment (FACILITATOR_*)
    settings = Settings()  # type: ignore[call-arg]
    uvicorn.run(
        build(settings), host=settings.host, port=settings.port, log_level="warning", access_log=False
    )


if __name__ == "__main__":
    main()
