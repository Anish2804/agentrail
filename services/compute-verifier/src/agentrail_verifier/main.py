"""`agentrail-verifier verify` (env VERIFIER_*) and `agentrail-verifier challenge` (env CHALLENGER_*)."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import random

import httpx
import uvicorn
from fastapi import FastAPI
from redis.asyncio import Redis

from agentrail_shared.compute import MarketplaceReader
from agentrail_shared.disputes import Disputes
from agentrail_shared.evm import Rpc, hex_to_bytes
from agentrail_verifier.app import create_challenger_app, create_verifier_app
from agentrail_verifier.challenger import Challenger, ChallengerConfig
from agentrail_verifier.settings import ChallengerSettings, VerifierSettings
from agentrail_verifier.store import AuditStore
from agentrail_verifier.verifier import Verifier
from agentrail_worker.container import open_sandbox
from agentrail_worker.main import VERIFIER_TIMEOUT_S, StartupError
from agentrail_worker.models import DEFAULT_DIR, load_manifest
from agentrail_worker.sandbox import SandboxError
from agentrail_worker.tx import TxSender

log = logging.getLogger("agentrail.verifier")


async def _http_server(app: FastAPI, host: str, port: int) -> None:
    cfg = uvicorn.Config(app, host=host, port=port, log_level="warning", access_log=False)
    await uvicorn.Server(cfg).serve()


async def _check_chain(rpc: Rpc, chain_id: int) -> None:
    if await rpc.chain_id() != chain_id:
        raise StartupError(f"RPC chain id differs from the configured {chain_id}")


async def verify(s: VerifierSettings) -> None:
    rpc = Rpc(s.rpc_url)
    try:
        await _check_chain(rpc, s.chain_id)
        chain = MarketplaceReader(rpc, s.marketplace)
        models = load_manifest(s.model_dir or DEFAULT_DIR)
        v = Verifier(
            key=hex_to_bytes(s.key.get_secret_value()),
            chain=chain,
            chain_id=s.chain_id,
            marketplace=s.marketplace,
            models=models,
            infer=await open_sandbox(s, list(models.values())),
        )
        if not await chain.is_verifier(v.address):
            raise StartupError(f"{v.address} is not a verifier on the marketplace")
        log.warning("verifier %s serving on %s:%s", v.address, s.host, s.port)
        await _http_server(create_verifier_app(v), s.host, s.port)
    finally:
        await rpc.aclose()


async def challenge(s: ChallengerSettings) -> None:
    rpc = Rpc(s.rpc_url)
    redis = Redis.from_url(s.redis_url)
    http = httpx.AsyncClient(timeout=VERIFIER_TIMEOUT_S, follow_redirects=False)
    try:
        await _check_chain(rpc, s.chain_id)
        chain = MarketplaceReader(rpc, s.marketplace)
        models = load_manifest(s.model_dir or DEFAULT_DIR)
        sender = TxSender(rpc, hex_to_bytes(s.key.get_secret_value()), s.chain_id)
        c = Challenger(
            ChallengerConfig(s.marketplace, s.sample_rate, s.max_bond),
            chain=chain,
            sender=sender,
            store=AuditStore(redis, s.namespace()),
            disputes=Disputes(chain, http, s.verifier_urls(), chain_id=s.chain_id, marketplace=s.marketplace),
            models=models,
            infer=await open_sandbox(s, list(models.values())),
            rand=random.SystemRandom().random,  # providers must not be able to predict the sample
        )
        stop = asyncio.Event()
        loop = asyncio.create_task(c.run(stop, s.interval_s))
        log.warning("challenger %s serving on %s:%s", sender.address, s.host, s.port)
        try:
            await _http_server(create_challenger_app(c), s.host, s.port)
        finally:
            stop.set()
            await loop
    finally:
        await http.aclose()
        await redis.aclose()
        await rpc.aclose()


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=os.environ.get("VERIFIER_LOG_LEVEL", "WARNING"), format="%(message)s")
    p = argparse.ArgumentParser(prog="agentrail-verifier")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("verify", help="serve signed re-runs of challenged jobs (env VERIFIER_*)")
    sub.add_parser("challenge", help="audit jobs and challenge wrong receipts (env CHALLENGER_*)")
    a = p.parse_args(argv)
    try:
        if a.cmd == "verify":
            asyncio.run(verify(VerifierSettings()))  # type: ignore[call-arg]
        else:
            asyncio.run(challenge(ChallengerSettings()))  # type: ignore[call-arg]
    except (StartupError, SandboxError) as e:
        raise SystemExit(f"agentrail-verifier: {e}") from e


if __name__ == "__main__":
    main()
