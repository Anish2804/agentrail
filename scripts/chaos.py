"""Chaos suite (Phase 9b, ADR-056): real services, real faults, and one question at the end: is anything lost?

Started by scripts/chaos.sh on a private Anvil fork with a throwaway database. The services reach the node,
Redis and Postgres only through `Proxy`, so an outage is a closed port and the shared containers keep running.
Every scenario breaks one thing while an agent pays over x402 and a buyer orders compute jobs, then repairs it
and measures the time until a payment works, every job has its receipt and the index is at the chain's head.

The final audit compares four independent books: the agent's ledger, the facilitator's rows, the token
contract and the marketplace. Recovery times depend on the short timers in `Suite.env` (production defaults
are longer).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import datetime
import json
import os
import secrets
import signal
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Final

import httpx
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from agentrail_agent.budget import SpendLedger, Status
from agentrail_agent.chain import RpcChainReader
from agentrail_agent.mandate import Mandate
from agentrail_agent.signer import SessionSigner
from agentrail_agent.transport import PaymentRefusedError, X402Transport
from agentrail_shared.compute import MarketplaceReader, SignedQuote, approve_data, create_job_data
from agentrail_shared.compute import Status as Job
from agentrail_shared.evm import Rpc, abi_decode, encode_call, hex_to_bytes
from agentrail_worker.tx import TxSender

CHAIN: Final = 31337
MODEL: Final = "agentrail/reference-mlp@1"
JOB_PRICE: Final = 250_000
CALL_PRICE: Final = 500  # POST /v1/hash
MERCHANT: Final = "0x00000000000000000000000000000000004E2C4a"
RPC_PORT, REDIS_PORT, PG_PORT = 18541, 18542, 18543
REDIS_DB = 11  # nobody else's: emptied before and after, a fork repeats the marketplace's address and job ids
FACILITATOR_PORT, API_PORT, WORKER_PORT = 18403, 18011, 18022
API: Final = f"http://127.0.0.1:{API_PORT}"
WORKER: Final = f"http://127.0.0.1:{WORKER_PORT}"
RECOVERY_LIMIT_S: Final = 60.0
OUTAGE_S: Final = 6.0
"""Longer than all attempts of a job take with the timers below (3 deliveries, 1.5 s apart)."""


class Proxy:
    """A TCP relay that can be cut: open connections drop and new ones are refused."""

    def __init__(self, port: int, target: tuple[str, int]) -> None:
        self._port, self._target = port, target
        self._server: asyncio.Server | None = None
        self._open: set[asyncio.StreamWriter] = set()

    async def heal(self) -> None:
        self._server = await asyncio.start_server(self._relay, "127.0.0.1", self._port)

    async def cut(self) -> None:
        assert self._server is not None  # noqa: S101
        self._server.close()
        for w in list(self._open):
            w.transport.abort()
        self._server = None

    async def _relay(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        try:
            up_r, up_w = await asyncio.open_connection(*self._target)
        except OSError:
            w.transport.abort()
            return
        self._open |= {w, up_w}

        async def pump(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
            with contextlib.suppress(OSError):
                while data := await src.read(65_536):
                    dst.write(data)
                    await dst.drain()
            dst.close()

        try:
            await asyncio.gather(pump(r, up_w), pump(up_r, w))
        finally:
            self._open -= {w, up_w}


class Suite:
    def __init__(self, a: argparse.Namespace) -> None:
        self.out, self.logs = Path(a.out), Path(a.logs)
        self.rpc = Rpc(a.rpc)
        self.db_url: str = os.environ["DATABASE_URL"]
        self.engine = create_async_engine(self.db_url)
        self.e = os.environ
        node, redis, pg = (httpx.URL(u) for u in (a.rpc, a.redis, self.db_url))
        self.proxies = {
            "rpc": Proxy(RPC_PORT, (node.host, node.port or 0)),
            "redis": Proxy(REDIS_PORT, (redis.host, redis.port or 0)),
            "postgres": Proxy(PG_PORT, (pg.host, pg.port or 0)),
        }
        self.redis_url = f"{a.redis}/{REDIS_DB}"
        self.db_path = f"{pg.userinfo.decode()}@127.0.0.1:{PG_PORT}{pg.path}"
        self.procs: dict[str, asyncio.subprocess.Process] = {}
        self.http = httpx.AsyncClient(timeout=30)
        self.market = MarketplaceReader(self.rpc, self.e["PHASE6_MARKETPLACE"])
        self.asset = self.e["PHASE4_USDC"]
        self.jobs: list[int] = []
        self.served = 0
        self.steps: list[dict[str, Any]] = []
        self.recovery: dict[str, dict[str, float]] = {}

        self.scenarios: dict[str, Callable[[], Awaitable[None]]] = {
            "rpc": lambda: self.outage("rpc"),
            "redis": lambda: self.outage("redis"),
            "postgres": lambda: self.outage("postgres"),
            "facilitator": self.facilitator_killed,
            "stall": self.chain_stalls,
            "worker": self.worker_killed,
            "reorg": self.reorg,
        }

    def check(self, name: str, ok: bool, detail: str) -> None:
        print(f"{name:<44} {'ok' if ok else 'FAIL':<4} {detail}", flush=True)
        self.steps.append({"name": name, "ok": ok, "detail": detail})

    # --------------------------------------------------------------- services

    async def env(self) -> dict[str, dict[str, str]]:
        async def text_of(sig: str) -> str:
            return str(abi_decode(["string"], await self.rpc.call(self.asset, encode_call(sig, [], [])))[0])

        name, version = await text_of("name()"), await text_of("version()")
        rpc, redis = f"http://127.0.0.1:{RPC_PORT}", f"redis://127.0.0.1:{REDIS_PORT}/{REDIS_DB}"
        return {
            "agentrail_facilitator.main": {
                "FACILITATOR_RPC_URL": rpc,
                "FACILITATOR_CHAIN_ID": str(CHAIN),
                "FACILITATOR_PRIVATE_KEY": self.e["ANVIL_FACILITATOR_KEY"],
                "FACILITATOR_DATABASE_URL": f"postgresql+asyncpg://{self.db_path}",
                "FACILITATOR_REDIS_URL": redis,
                "FACILITATOR_PORT": str(FACILITATOR_PORT),
                "FACILITATOR_ASSETS": json.dumps([{"address": self.asset, "name": name, "version": version}]),
                "FACILITATOR_PERMIT2_ENABLED": "false",
                "FACILITATOR_RECEIPT_TIMEOUT_S": "4",
                "FACILITATOR_RECONCILE_INTERVAL_S": "0.5",
                "FACILITATOR_STUCK_AFTER_S": "2",
            },
            "agentrail_api.main": {
                "API_FACILITATOR_URL": f"http://127.0.0.1:{FACILITATOR_PORT}",
                "API_RPC_URL": rpc,
                "API_CHAIN_ID": str(CHAIN),
                "API_ASSET": self.asset,
                "API_ASSET_NAME": name,
                "API_ASSET_VERSION": version,
                "API_PAY_TO": MERCHANT,
                "API_REDIS_URL": redis,
                "API_PORT": str(API_PORT),
                "API_PUBLIC_BASE_URL": API,
            },
            "agentrail_worker.main": {
                "WORKER_RPC_URL": rpc,
                "WORKER_CHAIN_ID": str(CHAIN),
                "WORKER_MARKETPLACE": self.e["PHASE6_MARKETPLACE"],
                "WORKER_PROVIDER": self.e["PHASE6_PROVIDER"],
                "WORKER_SIGNER_KEY": self.e["PHASE6_WORKER_SIGNER_KEY"],
                "WORKER_RELAYER_KEY": self.e["PHASE6_PROVIDER_KEY"],
                "WORKER_REDIS_URL": redis,
                "WORKER_PRICES": json.dumps({MODEL: JOB_PRICE}),
                "WORKER_PORT": str(WORKER_PORT),
                "WORKER_CLAIM_IDLE_MS": "1500",
                "WORKER_SETTLE_INTERVAL_S": "0.5",
            },
            "agentrail_indexer.main": {
                "INDEXER_RPC_URL": rpc,
                "INDEXER_DATABASE_URL": f"postgresql+asyncpg://{self.db_path}",
            },
        }

    async def start(self, module: str, health: str) -> None:
        argv = [sys.executable, "-m", module]
        argv += {"agentrail_worker.main": ["serve"], "agentrail_indexer.main": ["run"]}.get(module, [])
        with (self.logs / f"chaos-{module.removesuffix('.main')}.log").open("ab") as log:
            self.procs[module] = await asyncio.create_subprocess_exec(
                *argv, stdout=log, stderr=log, env={**self.e, **(await self.env())[module]}
            )
        await self.until(lambda: self.healthy(health), f"{module} healthy")

    async def healthy(self, url: str) -> bool:
        with contextlib.suppress(httpx.HTTPError):
            return (await self.http.get(url)).status_code == 200  # noqa: PLR2004
        return False

    async def start_facilitator(self) -> None:
        await self.start("agentrail_facilitator.main", f"http://127.0.0.1:{FACILITATOR_PORT}/health")

    async def start_worker(self) -> None:
        await self.start("agentrail_worker.main", f"{WORKER}/health")

    async def kill(self, module: str) -> None:
        self.procs[module].send_signal(signal.SIGKILL)
        await self.procs[module].wait()

    async def until(self, ready: Callable[[], Awaitable[bool]], what: str) -> float:
        """Seconds until `ready`; the suite stops if that takes longer than the limit."""
        began = time.monotonic()
        while not await ready():
            if time.monotonic() - began > RECOVERY_LIMIT_S:
                raise SystemExit(f"chaos: not within {RECOVERY_LIMIT_S:.0f} s: {what}")
            await asyncio.sleep(0.1)
        return time.monotonic() - began

    # --------------------------------------------------------------- the agent and the buyer

    async def people(self) -> None:
        now = await self.market.now()
        self.agent = X402Transport(
            mandate=Mandate.model_validate(
                {
                    "chain_id": CHAIN,
                    "account": self.e["PHASE4_ACCOUNT"],
                    "signer": self.e["PHASE4_AGENT"],
                    "validator": self.e["PHASE4_VALIDATOR"],
                    "asset": self.asset,
                    "max_per_payment": CALL_PRICE,
                    "daily_limit": 1_000_000,
                    "max_payments_per_day": 64,
                    "pay_to": [MERCHANT],
                    "hosts": [f"127.0.0.1:{API_PORT}"],
                    "expires_at": now + 86_400,
                    # these stop an agent after a few unknown outcomes (ADR-040): off, to measure the services
                    "risk": {"max_unknown": None, "max_payments_per_minute": None},
                }
            ),
            signer=SessionSigner(hex_to_bytes(self.e["PHASE4_AGENT_KEY"])),
            chain=RpcChainReader(self.rpc),
            ledger=SpendLedger(),
            http=self.http,
        )
        self.buyer = TxSender(self.rpc, secrets.token_bytes(32), CHAIN)
        await self.rpc.request("anvil_setBalance", [self.buyer.address, hex(10**20)])
        deployer = TxSender(self.rpc, hex_to_bytes(self.e["ANVIL_DEPLOYER_PRIVATE_KEY"]), CHAIN)
        mint = encode_call("mint(address,uint256)", ["address", "uint256"], [self.buyer.address, 10**9])
        await deployer.send(self.e["PHASE6_USDC"], mint)
        await self.buyer.send(self.e["PHASE6_USDC"], approve_data(self.e["PHASE6_MARKETPLACE"], 10**9))

    async def pay(self) -> str:
        """One paid call: "served", or why not."""
        try:
            await self.agent.fetch(f"{API}/v1/hash", method="POST", json_body={"text": "chaos"})
        except PaymentRefusedError as e:
            return f"{e.reason}: {e.detail}"
        except httpx.HTTPError as e:  # before anything was signed
            return type(e).__name__
        self.served += 1
        return "served"

    async def order(self) -> tuple[int, bytes]:
        """A job on the chain; the worker does not know its input yet."""
        data = secrets.token_hex(16).encode()
        body = {"buyer": self.buyer.address, "model": MODEL, "input": base64.b64encode(data).decode()}
        r = await self.http.post(f"{WORKER}/v1/quotes", json=body)
        r.raise_for_status()
        raw = await self.rpc.call(self.e["PHASE6_MARKETPLACE"], encode_call("nextJobId()", [], []))
        await self.buyer.send(
            self.e["PHASE6_MARKETPLACE"], create_job_data(SignedQuote.model_validate(r.json()))
        )
        self.jobs.append(int.from_bytes(raw))
        return self.jobs[-1], data

    async def hand_in(self, job: tuple[int, bytes]) -> None:
        body = {"jobId": job[0], "input": base64.b64encode(job[1]).decode()}
        (await self.http.post(f"{WORKER}/v1/jobs", json=body)).raise_for_status()

    # --------------------------------------------------------------- probes

    async def row(self, nonce: str) -> tuple[str, str | None]:
        q = text("SELECT status, tx_hash FROM x402_payments WHERE nonce = :n")
        async with self.engine.connect() as c:
            r = (await c.execute(q, {"n": nonce})).first()
        return ("none", None) if r is None else (str(r[0]), r[1])

    async def nonce_used(self, nonce: str) -> bool:
        return await RpcChainReader(self.rpc).nonce_used(
            self.asset, self.e["PHASE4_ACCOUNT"], hex_to_bytes(nonce)
        )

    async def pays(self) -> bool:
        return await self.pay() == "served"

    async def receipts(self) -> bool:
        return all([(await self.market.job(j)).status is not Job.CREATED for j in self.jobs])

    async def index_at_head(self) -> bool:
        with contextlib.suppress(httpx.HTTPError):
            r = await self.http.get(f"http://127.0.0.1:{self.e['INDEXER_PORT']}/v1/status")
            head = int((await self.rpc.latest_block())["number"], 16)
            if r.status_code == 200:  # noqa: PLR2004
                at = r.json()["asOf"]
                return bool(head - at["block"] <= 1 and at["hash"] == await self.rpc.block_hash(at["block"]))
        return False

    async def recovered(self, name: str, *extra: tuple[str, Callable[[], Awaitable[bool]]]) -> None:
        probes = [("payment", self.pays), ("jobs", self.receipts), ("index", self.index_at_head), *extra]
        took = await asyncio.gather(*(self.until(p, f"{name}: {what}") for what, p in probes))
        self.recovery[name] = {p[0]: round(s, 1) for p, s in zip(probes, took, strict=True)}
        self.check(f"{name}_recovers", True, ", ".join(f"{k} {v} s" for k, v in self.recovery[name].items()))

    async def mining(self, on: bool) -> None:
        await self.rpc.request("evm_setIntervalMining", [1 if on else 0])

    async def warp(self, seconds: int) -> None:
        await self.rpc.request("evm_increaseTime", [seconds])
        await self.rpc.request("evm_mine")

    # --------------------------------------------------------------- scenarios

    async def outage(self, what: str) -> None:
        """`what` is unreachable while a job runs and an agent pays."""
        jobs = [await self.order() for _ in range(2)]
        for j in jobs:
            await self.hand_in(j)
        await self.proxies[what].cut()
        said, _ = await asyncio.gather(self.pay(), asyncio.sleep(OUTAGE_S))
        open_ = [e for e in self.agent.ledger.entries() if e.status is Status.UNKNOWN]
        charged = [e for e in open_ if e.nonce is not None and await self.nonce_used(e.nonce)]
        self.check(f"{what}_down_charges_nobody", said != "served" and not charged, f"the agent got {said}")
        await self.proxies[what].heal()
        await self.recovered(f"{what}_down")

    async def in_flight(self) -> tuple[asyncio.Task[str], str]:
        """A payment whose transaction the node has but no block does (mining is off)."""
        known = {e.id for e in self.agent.ledger.entries()}
        paying = asyncio.create_task(self.pay())
        nonce = ""

        async def broadcast() -> bool:
            nonlocal nonce
            nonce = next(
                (e.nonce for e in self.agent.ledger.entries() if e.id not in known and e.nonce is not None),
                "",
            )
            tx = (await self.row(nonce))[1] if nonce else None
            return tx is not None and await self.rpc.transaction(tx) is not None

        await self.until(broadcast, "a settlement in flight")
        return paying, nonce

    async def settled(self, nonce: str) -> bool:
        return (await self.row(nonce))[0] == "settled" and await self.nonce_used(nonce)

    async def facilitator_killed(self) -> None:
        await self.mining(on=False)
        paying, nonce = await self.in_flight()
        await self.kill("agentrail_facilitator.main")
        said = await paying
        down = await self.pay()  # and one while it is gone
        counted = [e.status for e in self.agent.ledger.entries() if e.nonce == nonce]
        self.check(
            "facilitator_killed_in_settlement",
            counted == [Status.UNKNOWN] and down != "served",
            f"the agent got {said} and keeps the amount reserved; while it is gone: {down}",
        )
        await self.mining(on=True)
        await self.start_facilitator()
        await self.recovered("facilitator_killed", ("open settlement", lambda: self.settled(nonce)))

    async def chain_stalls(self) -> None:
        await self.mining(on=False)
        paying, nonce = await self.in_flight()
        said = await paying  # the facilitator answers "pending" after its receipt timeout
        counted = [e.status for e in self.agent.ledger.entries() if e.nonce == nonce]
        self.check("chain_stall_keeps_payment_reserved", counted == [Status.UNKNOWN], f"the agent got {said}")
        await self.mining(on=True)
        await self.recovered("chain_stalled", ("open settlement", lambda: self.settled(nonce)))

    async def worker_killed(self) -> None:
        for j in [await self.order() for _ in range(3)]:
            await self.hand_in(j)
        await self.kill("agentrail_worker.main")
        left = [j for j in self.jobs[-3:] if (await self.market.job(j)).status is Job.CREATED]
        self.check("worker_killed_with_open_jobs", bool(left), f"{len(left)} of 3 jobs without a receipt")
        await self.start_worker()
        await self.recovered("worker_killed")

    async def reorg(self) -> None:
        """The chain drops a settled payment and a receipt that both services had already reported."""
        job = await self.order()
        base = await self.rpc.block_number()
        await self.hand_in(job)
        await self.until(self.receipts, "the receipt before the reorg")
        if await self.pay() != "served":
            raise SystemExit("chaos: the payment before the reorg failed")
        nonce = self.agent.ledger.entries()[-1].nonce or ""
        await self.mining(on=False)
        await self.rpc.request("anvil_reorg", [await self.rpc.block_number() - base, []])
        gone = not await self.nonce_used(nonce) and (await self.market.job(job[0])).status is Job.CREATED
        self.check("reorg_drops_payment_and_receipt", gone, f"blocks above {base} replaced by empty ones")
        await self.mining(on=True)
        await self.recovered("reorg", ("dropped settlement", lambda: self.settled(nonce)))

    # --------------------------------------------------------------- audit

    async def audit(self) -> None:
        await self.warp(130)  # every authorization that was never used is now expired
        await self.agent.reconcile()
        entries = self.agent.ledger.entries()
        ledger = {e.nonce for e in entries if e.status is Status.SETTLED}
        async with self.engine.connect() as c:
            rows = (await c.execute(text("SELECT nonce, status FROM x402_payments"))).all()
        books = {str(n) for n, s in rows if s == "settled"}
        open_ = [n for n, s in rows if s not in ("settled", "failed")] + [
            e.id for e in entries if e.status is not Status.SETTLED
        ]
        raw = await self.rpc.call(self.asset, encode_call("balanceOf(address)", ["address"], [MERCHANT]))
        paid = int.from_bytes(raw)
        on_chain = [n for n, _ in rows if await self.nonce_used(str(n))]
        self.lost_payments = len(ledger ^ books) + len(set(on_chain) ^ books) + len(open_)
        same = self.lost_payments == 0 and paid == len(books) * CALL_PRICE
        self.check(
            "agent_facilitator_and_token_agree",
            same,
            f"ledger {len(ledger)}, facilitator {len(books)}, token {paid // CALL_PRICE}; open {len(open_)}; "
            f"{len(books) - self.served} settled after the agent had been told the outcome is unknown",
        )
        self.unserved = len(books) - self.served  # the agent kept them reserved, so the books still agree

        await self.warp(301)

        async def finalized() -> bool:
            return all([(await self.market.job(j)).status is Job.FINALIZED for j in self.jobs])

        with contextlib.suppress(SystemExit):
            await self.until(finalized, "every job finalized")
        states = [(await self.market.job(j)).status for j in self.jobs]
        self.lost_jobs = sum(s is not Job.FINALIZED for s in states)
        fee = sum([(await self.market.job(j)).fee for j in self.jobs])
        owed = await self.market.claimable(self.e["PHASE6_PROVIDER"])
        self.check(
            "every_job_finalized_and_paid_once",
            self.lost_jobs == 0 and owed == len(self.jobs) * JOB_PRICE - fee,
            f"{len(states) - self.lost_jobs} of {len(states)} jobs; provider is owed {owed} (fees {fee})",
        )

    async def empty_redis(self) -> None:
        async with Redis.from_url(self.redis_url) as r:
            await r.flushdb()

    async def run(self, names: list[str]) -> None:
        await self.empty_redis()
        for p in self.proxies.values():
            await p.heal()
        await self.mining(on=True)
        await self.people()
        await self.start_facilitator()
        await asyncio.gather(
            self.start("agentrail_api.main", f"{API}/health"),
            self.start_worker(),
            self.start("agentrail_indexer.main", f"http://127.0.0.1:{self.e['INDEXER_PORT']}/health"),
        )
        await self.hand_in(await self.order())
        await self.recovered("nothing_broken")
        for name in names:
            await self.scenarios[name]()
        await self.audit()

    async def close(self) -> None:
        for p in self.procs.values():
            if p.returncode is None:
                p.terminate()
        for p in self.procs.values():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(p.wait(), 10)
            if p.returncode is None:
                p.kill()
        await self.empty_redis()
        await self.http.aclose()
        await self.rpc.aclose()
        await self.engine.dispose()


async def main() -> int:
    p = argparse.ArgumentParser()
    for name in ("rpc", "redis", "out", "logs"):
        p.add_argument(f"--{name}", required=True)
    p.add_argument("--only", default="", help="comma-separated scenarios (default: all)")
    a = p.parse_args()
    s = Suite(a)
    began = time.monotonic()
    try:
        await s.run([n for n in a.only.split(",") if n] or list(s.scenarios))
    finally:
        await s.close()
    good = sum(x["ok"] for x in s.steps)
    report = {
        "date": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
        "command": "make chaos",
        "chainId": CHAIN,
        "outageSeconds": OUTAGE_S,
        "lostPayments": s.lost_payments,
        "lostJobs": s.lost_jobs,
        "settledWithoutAnswer": s.unserved,
        "payments": s.served + s.unserved,
        "jobs": len(s.jobs),
        "recoverySeconds": s.recovery,
        "steps": s.steps,
    }
    s.out.write_text(json.dumps(report, indent=2) + "\n")
    print(f"chaos: {good}/{len(s.steps)} in {time.monotonic() - began:.0f} s")
    return 0 if good == len(s.steps) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
