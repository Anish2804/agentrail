"""E3 / E4: cheat detection by sampling rate and false slashes, on the real ComputeMarketplace (local Anvil).

    python services/compute-verifier/tests/dispute_eval.py --env packages/contracts/e2e-out/phase6-env.txt \
        --jobs 200 --rates 1.0,0.1 --seed 1 --out report.json

Needs a marketplace from script/Phase6Compute.s.sol (`make eval-disputes` runs it first). Every job is a
real on-chain job: quote, createJob, receipt, audit and, where the bot finds a cheat, challenge,
attestations and slash. The worker, challenger and verifiers are the production classes in one process, and
the model runs there too (the sandbox's own `infer`, no child process), to keep 400 jobs fast. Half the jobs
are cheated on. Outcomes are read from the chain and compared with which jobs were really cheated on. Counts
only: this says nothing about latency.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import json
import os
import random
import secrets
from pathlib import Path
from typing import Any

import httpx
from eth_account import Account
from redis.asyncio import Redis

from agentrail_shared.compute import MarketplaceReader, Status, approve_data, create_job_data
from agentrail_shared.disputes import Disputes
from agentrail_shared.evm import Rpc, encode_call, hex_to_bytes
from agentrail_verifier.app import create_verifier_app
from agentrail_verifier.challenger import Challenger, ChallengerConfig
from agentrail_verifier.store import AuditStore
from agentrail_verifier.verifier import Verifier
from agentrail_worker.cheat import cheating, cheats_on
from agentrail_worker.jobs import JobStore
from agentrail_worker.models import Model, load_manifest
from agentrail_worker.queue import JobQueue
from agentrail_worker.sandbox import infer
from agentrail_worker.service import Worker, WorkerConfig
from agentrail_worker.tx import TxSender

CHAIN = 31337
MODEL = "agentrail/reference-mlp@1"
PRICE = 250_000
CHEAT_RATE = 0.5
FUNDS = 1_000_000_000


async def run_model(m: Model, data: bytes) -> bytes:
    return infer(m.name, str(m.path), data)


class MiningRpc(Rpc):
    """Mines each transaction at once instead of waiting for the local stack's one-second blocks."""

    async def send_raw_transaction(self, raw: bytes) -> str:
        tx_hash = await super().send_raw_transaction(raw)
        await self.request("evm_mine")
        return tx_hash


class LocalVerifiers(httpx.AsyncBaseTransport):
    def __init__(self, apps: dict[str, Any]) -> None:
        self._t = {name: httpx.ASGITransport(app=app) for name, app in apps.items()}

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self._t[request.url.host].handle_async_request(request)


class Bench:
    def __init__(self, rpc: Rpc, redis: Redis, env: dict[str, str]) -> None:
        self.rpc, self.redis, self.env = rpc, redis, env
        self.market = env["PHASE6_MARKETPLACE"]
        self.chain = MarketplaceReader(rpc, self.market)
        self.models = load_manifest()

    def sender(self, key: str | bytes) -> TxSender:
        return TxSender(self.rpc, hex_to_bytes(key) if isinstance(key, str) else key, CHAIN)

    async def fund(self, deployer: TxSender, who: TxSender) -> None:
        """ETH and test USDC for a throwaway account, which lets the marketplace pull its USDC."""
        await self.rpc.request("anvil_setBalance", [who.address, hex(10**20)])
        mint = encode_call("mint(address,uint256)", ["address", "uint256"], [who.address, FUNDS])
        await deployer.send(self.env["PHASE6_USDC"], mint)
        await who.send(self.env["PHASE6_USDC"], approve_data(self.market, FUNDS))

    async def run(self, rate: float, jobs: int, seed: int) -> dict[str, Any]:
        deployer = self.sender(os.environ["ANVIL_DEPLOYER_PRIVATE_KEY"])
        provider = self.sender(self.env["PHASE6_PROVIDER_KEY"])
        buyer, bot = self.sender(secrets.token_bytes(32)), self.sender(secrets.token_bytes(32))
        for who in (buyer, bot, provider):
            await self.fund(deployer, who)
        # every open job locks collateral: enough stake for the whole run
        await provider.send(self.market, encode_call("addStake(uint128)", ["uint128"], [jobs * PRICE * 2]))
        keys = [secrets.token_bytes(32) for _ in range(2)]
        verifiers = [str(Account.from_key(k).address) for k in keys]

        async def register(enabled: bool) -> None:
            for v in verifiers:
                data = encode_call("setVerifier(address,bool)", ["address", "bool"], [v, enabled])
                await deployer.send(self.market, data)

        await register(True)
        apps = {
            f"v{i}": create_verifier_app(
                Verifier(
                    key=k,
                    chain=self.chain,
                    chain_id=CHAIN,
                    marketplace=self.market,
                    models=self.models,
                    infer=run_model,
                )
            )
            for i, k in enumerate(keys)
        }
        ns = f"agentrail:eval:{secrets.token_hex(4)}"
        async with httpx.AsyncClient(transport=LocalVerifiers(apps)) as http:
            disputes = Disputes(
                self.chain, http, [f"http://{n}" for n in apps], chain_id=CHAIN, marketplace=self.market
            )
            worker = Worker(
                WorkerConfig(CHAIN, self.market, self.env["PHASE6_PROVIDER"], {MODEL: PRICE}, 120, 900),
                models=self.models,
                signer_key=hex_to_bytes(self.env["PHASE6_WORKER_SIGNER_KEY"]),
                chain=self.chain,
                sender=provider,
                queue=JobQueue(self.redis, ns),
                store=JobStore(self.redis, ns),
                infer=cheating(run_model, CHEAT_RATE),
                disputes=disputes,
            )
            challenger = Challenger(
                ChallengerConfig(self.market, rate, 2 * PRICE),
                chain=self.chain,
                sender=bot,
                store=AuditStore(self.redis, ns),
                disputes=disputes,
                models=self.models,
                infer=run_model,
                rand=random.Random(seed).random,  # noqa: S311  (seeded on purpose: reproducible sample)
            )
            await worker.queue.ensure_group()
            got = {"cheated": 0, "cheated_slashed": 0, "honest": 0, "honest_slashed": 0, "audited": 0}
            for i in range(jobs):
                data = f"seed {seed} rate {rate} review {i}".encode()
                sq = await worker.quote(buyer.address, MODEL, data)
                job_id = await self._next_id()
                await buyer.send(self.market, create_job_data(sq))
                await worker.accept(job_id, data)
                d = await worker.queue.next("eval", block_ms=1000)
                if d is None:
                    raise RuntimeError("job was not queued")
                await worker.handle(d)
                await challenger.accept(job_id, data)
                got["audited"] += len(await challenger.store.open_jobs())
                await challenger.tick()
                status = (await self.chain.job(job_id)).status
                if status not in (Status.SUBMITTED, Status.SLASHED):
                    raise RuntimeError(f"job {job_id} ended as {status.name}")
                kind = "cheated" if cheats_on(data, CHEAT_RATE) else "honest"
                got[kind] += 1
                if status is Status.SLASHED:
                    got[f"{kind}_slashed"] += 1
                    # the provider comes back after each slash, or the run would end at the first one
                    await provider.send(self.market, encode_call("setActive(bool)", ["bool"], [True]))
        await register(False)
        async for key in self.redis.scan_iter(f"{ns}:*"):
            await self.redis.delete(key)
        return {"sampling": rate, "jobs": jobs, **got}

    async def _next_id(self) -> int:
        return int.from_bytes(await self.rpc.call(self.market, encode_call("nextJobId()", [], [])))


async def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--env", required=True, type=Path)
    p.add_argument("--rpc", default="http://127.0.0.1:18545")
    p.add_argument("--redis", default="redis://127.0.0.1:16380/0")
    p.add_argument("--jobs", type=int, default=200)
    p.add_argument("--rates", default="1.0,0.1")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--out", type=Path)
    a = p.parse_args()
    env = dict(line.split("=", 1) for line in a.env.read_text().split())
    rpc, redis = MiningRpc(a.rpc), Redis.from_url(a.redis)
    try:
        if await rpc.chain_id() != CHAIN:
            raise SystemExit("dispute_eval: local Anvil only")
        bench = Bench(rpc, redis, env)
        runs = [await bench.run(float(r), a.jobs, a.seed) for r in a.rates.split(",")]
        balance = await bench.chain.token_balance(bench.market)
        owed = int.from_bytes(await rpc.call(bench.market, encode_call("liabilities()", [], [])))
    finally:
        await redis.aclose()
        await rpc.aclose()
    report = {
        "date": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "seed": a.seed,
        "cheatRate": CHEAT_RATE,
        "runs": runs,
        "marketplaceBalance": balance,
        "liabilities": owed,
    }
    text = json.dumps(report, indent=2)
    print(text)
    if a.out:
        a.out.write_text(text)
    full = [r for r in runs if r["sampling"] >= 1]
    ok = (
        balance >= owed
        and all(r["honest_slashed"] == 0 for r in runs)
        and all(r["cheated_slashed"] == r["cheated"] for r in full)
    )
    if not ok:
        raise SystemExit("dispute_eval: FAILED (missed cheat at 100% sampling, false slash, or insolvent)")


if __name__ == "__main__":
    asyncio.run(main())
