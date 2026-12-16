"""`agentrail-worker serve`: HTTP API, queue consumers and settler in one process (env WORKER_*)."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import socket

import uvicorn
from redis.asyncio import Redis

from agentrail_shared.compute import MarketplaceReader
from agentrail_shared.evm import Rpc, hex_to_bytes, same_address
from agentrail_worker.app import create_app
from agentrail_worker.jobs import JobStore
from agentrail_worker.models import DEFAULT_DIR, Model, load_manifest
from agentrail_worker.queue import JobQueue
from agentrail_worker.sandbox import Request, run_sandboxed
from agentrail_worker.service import Worker, WorkerConfig
from agentrail_worker.settings import WorkerSettings
from agentrail_worker.tx import TxSender

log = logging.getLogger("agentrail.worker")


class StartupError(Exception):
    pass


class RpcChain(MarketplaceReader):
    async def now(self) -> int:
        return int((await self._rpc.latest_block())["timestamp"], 16)


async def sandboxed(model: Model, data: bytes) -> bytes:
    return await run_sandboxed(Request(model.name, model.path, data))


async def serve(s: WorkerSettings) -> None:
    rpc = Rpc(s.rpc_url)
    redis = Redis.from_url(s.redis_url)
    try:
        if await rpc.chain_id() != s.chain_id:
            raise StartupError(f"RPC chain id differs from WORKER_CHAIN_ID {s.chain_id}")
        signer_key = hex_to_bytes(s.signer_key.get_secret_value())
        chain = RpcChain(rpc, s.marketplace)
        sender = TxSender(rpc, hex_to_bytes(s.relayer_key.get_secret_value()), s.chain_id)
        from eth_account import Account  # noqa: PLC0415

        p = await chain.provider(s.provider)
        if not same_address(p.signer, Account.from_key(signer_key).address):
            raise StartupError("WORKER_SIGNER_KEY is not the provider's on-chain signer")
        if not p.active:
            raise StartupError("provider is not active on the marketplace")
        ns = s.namespace()
        queue = JobQueue(redis, ns, claim_idle_ms=s.claim_idle_ms, max_deliveries=s.max_deliveries)
        await queue.ensure_group()
        worker = Worker(
            WorkerConfig(s.chain_id, s.marketplace, s.provider, s.price_table(), s.quote_ttl_s, s.job_ttl_s),
            models=load_manifest(s.model_dir or DEFAULT_DIR),
            signer_key=signer_key,
            chain=chain,
            sender=sender,
            queue=queue,
            store=JobStore(redis, ns),
            infer=sandboxed,
        )
        stop = asyncio.Event()
        base = f"{socket.gethostname()}-{os.getpid()}"
        tasks = [asyncio.create_task(worker.consume(f"{base}-{i}", stop)) for i in range(s.consumers)]
        tasks.append(asyncio.create_task(worker.settle(stop, s.settle_interval_s)))
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(worker), host=s.host, port=s.port, log_level="warning", access_log=False
            )
        )
        log.warning("worker %s serving on %s:%s (%d consumers)", sender.address, s.host, s.port, s.consumers)
        try:
            await server.serve()
        finally:
            stop.set()
            await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        await redis.aclose()
        await rpc.aclose()


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=os.environ.get("WORKER_LOG_LEVEL", "WARNING"), format="%(message)s")
    p = argparse.ArgumentParser(prog="agentrail-worker")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="run the worker (configuration from WORKER_* environment variables)")
    p.parse_args(argv)
    try:
        asyncio.run(serve(WorkerSettings()))  # type: ignore[call-arg]
    except StartupError as e:
        raise SystemExit(f"agentrail-worker: {e}") from e


if __name__ == "__main__":
    main()
