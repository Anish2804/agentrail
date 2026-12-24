"""`agentrail-indexer run` (env INDEXER_*) and `agentrail-indexer sources` (prints INDEXER_SOURCES)."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from pathlib import Path
from typing import Any

import uvicorn
from sqlalchemy.ext.asyncio import create_async_engine

from agentrail_indexer.app import create_app
from agentrail_indexer.chain import RpcNode
from agentrail_indexer.indexer import Indexer, Metrics
from agentrail_indexer.settings import Settings
from agentrail_indexer.sources import Sources
from agentrail_indexer.store import Store
from agentrail_shared.evm import Rpc
from agentrail_shared.metrics import Registry

ANVIL = 31337
_STD = set(vars(logging.makeLogRecord({})))


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, Any] = {
            "ts": round(record.created, 3),
            "level": record.levelname,
            "event": record.getMessage(),
        }
        out |= {k: v for k, v in vars(record).items() if k not in _STD}
        if record.exc_info and record.exc_info[1] is not None:
            out["error"] = f"{type(record.exc_info[1]).__name__}: {record.exc_info[1]}"[:300]
        return json.dumps(out, default=str)


async def run(s: Settings) -> None:
    rpc = Rpc(s.rpc_url)
    engine = create_async_engine(s.database_url, pool_size=5, max_overflow=10)
    store = Store(engine, s.chain_id)
    indexer = Indexer(
        RpcNode(rpc),
        store,
        s.sources,
        metrics=Metrics(Registry()),
        range_size=s.range_size,
        tip_window=s.tip_window,
        # public nodes no longer have the first blocks, and a public chain does not restart
        anchor=0 if s.chain_id == ANVIL else s.sources.start_block,
    )
    stop = asyncio.Event()
    try:
        if await rpc.chain_id() != s.chain_id:
            raise SystemExit(f"agentrail-indexer: RPC chain id differs from the configured {s.chain_id}")
        loop = asyncio.create_task(indexer.run(stop, s.interval_s))
        logging.getLogger("agentrail.indexer").info("started", extra={"chain": s.chain_id, "port": s.port})
        cfg = uvicorn.Config(
            create_app(store, indexer, max_streams=s.max_streams),
            host=s.host,
            port=s.port,
            log_level="warning",
            access_log=False,
            timeout_graceful_shutdown=2,  # open streams never end by themselves
        )
        try:
            await uvicorn.Server(cfg).serve()
        finally:
            stop.set()
            await loop
    finally:
        await engine.dispose()
        await rpc.aclose()


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="agentrail-indexer")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run", help="index the chain and serve the API (env INDEXER_*)")
    src = sub.add_parser("sources", help="INDEXER_SOURCES from a deployments/<chainId>.json")
    src.add_argument("--deployment", required=True, type=Path)
    src.add_argument("--marketplace", action="append", default=[])
    a = p.parse_args(argv)
    if a.cmd == "sources":
        found = Sources.from_deployment(json.loads(a.deployment.read_text()), a.marketplace)
        print(found.model_dump_json())
        return
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.WARNING, handlers=[handler])
    logging.getLogger("agentrail").setLevel(logging.INFO)
    asyncio.run(run(Settings()))  # type: ignore[call-arg]


if __name__ == "__main__":
    main()
