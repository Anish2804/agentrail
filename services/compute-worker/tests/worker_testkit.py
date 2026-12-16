"""Worker test kit.

Real Redis (lite stack, DB 13; skipped without it unless AGENTRAIL_REQUIRE_SERVICES=1) and a
FakeMarketplace that enforces submitReceipt / finalize like ComputeMarketplace (signature checks included),
driven through a FakeSender that decodes the worker's calldata.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace

import pytest
from eth_account import Account
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from agentrail_shared.compute import Job, Provider, Status, input_hash, receipt_digest
from agentrail_shared.evm import Receipt, abi_decode, recover_digest, same_address, selector
from agentrail_worker.jobs import JobStore
from agentrail_worker.main import sandboxed
from agentrail_worker.models import Model, load_manifest
from agentrail_worker.queue import JobQueue
from agentrail_worker.service import Worker, WorkerConfig
from agentrail_worker.tx import TxError

REDIS_URL = os.environ.get("REDIS_URL", "redis://127.0.0.1:16380/0").rsplit("/", 1)[0] + "/13"
CHAIN = 31337
MARKET = "0x2e234DAe75C793f67A35089C9d99245E1C58470b"
PROVIDER = "0x9B78803558F9Ea56F4f0a966322C8dD9B2fBebc0"
BUYER = "0x0fF93eDfa7FB7Ad5E962E4C0EdB9207C03a0fe02"
SIGNER_KEY = bytes.fromhex("51" * 32)
SIGNER = Account.from_key(SIGNER_KEY).address
MODEL_NAME = "agentrail/reference-mlp@1"
PRICE = 250_000
WINDOW = 300
NOW = 1_800_000_000


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    r = Redis.from_url(REDIS_URL)
    try:
        await r.ping()
    except (OSError, ConnectionError, RedisConnectionError) as e:
        await r.aclose()
        if os.environ.get("AGENTRAIL_REQUIRE_SERVICES") == "1":
            raise
        pytest.skip(f"Redis not available ({type(e).__name__})")
    await r.flushdb()
    yield r
    await r.flushdb()
    await r.aclose()


class FakeMarketplace:
    def __init__(self) -> None:
        self.now_ = NOW
        self.provider_ = Provider(SIGNER, True, 0, 0, 0, 100_000_000, 0, 0)
        self.jobs: dict[int, Job] = {}
        self.next_id = 1

    async def now(self) -> int:
        return self.now_

    async def job(self, job_id: int) -> Job:
        return self.jobs.get(job_id) or Job(
            BUYER, "0x" + "00" * 20, b"", b"", b"", 0, 0, 0, 0, 0, Status.NONE
        )

    async def provider(self, address: str) -> Provider:
        assert same_address(address, PROVIDER)
        return self.provider_

    def create(self, data: bytes, *, model: Model, provider: str = PROVIDER, ttl: int = 900) -> int:
        jid = self.next_id
        self.next_id += 1
        self.jobs[jid] = Job(
            BUYER,
            provider,
            model.model_id,
            input_hash(data),
            bytes(32),
            PRICE,
            0,
            0,
            self.now_ + ttl,
            0,
            Status.CREATED,
        )
        return jid


class FakeSender:
    address = "0x00000000000000000000000000000000000000aa"

    def __init__(self, market: FakeMarketplace) -> None:
        self.m = market
        self.sent: list[tuple[str, int]] = []

    async def send(self, to: str, data: bytes) -> Receipt:
        assert same_address(to, MARKET)
        sel, args = data[:4], data[4:]
        if sel == selector("submitReceipt(uint256,bytes32,bytes)"):
            jid, out_h, sig = abi_decode(["uint256", "bytes32", "bytes"], args)
            j = self.m.jobs.get(jid)
            if j is None or j.status is not Status.CREATED or self.m.now_ > j.deadline:
                raise TxError("submitReceipt reverted")
            d = receipt_digest(jid, j.model_id, j.input_hash, out_h, chain_id=CHAIN, marketplace=MARKET)
            if not same_address(recover_digest(d, sig) or "", self.m.provider_.signer):
                raise TxError("InvalidSignature")
            self.m.jobs[jid] = replace(
                j, output_hash=out_h, finalize_after=self.m.now_ + WINDOW, status=Status.SUBMITTED
            )
            self.sent.append(("submitReceipt", jid))
        elif sel == selector("finalize(uint256)"):
            (jid,) = abi_decode(["uint256"], args)
            j = self.m.jobs[jid]
            if j.status is not Status.SUBMITTED or self.m.now_ < j.finalize_after:
                raise TxError("finalize reverted")
            self.m.jobs[jid] = replace(j, status=Status.FINALIZED)
            self.sent.append(("finalize", jid))
        else:
            raise AssertionError("unexpected call")
        return Receipt("0x" + secrets.token_hex(32), 1, 1, 21_000, ())


@pytest.fixture
def model() -> Model:
    return load_manifest()[MODEL_NAME]


def make_worker(
    redis: Redis,
    market: FakeMarketplace,
    *,
    infer: Callable[[Model, bytes], Awaitable[bytes]] = sandboxed,
    claim_idle_ms: int = 30_000,
    max_deliveries: int = 3,
) -> tuple[Worker, FakeSender]:
    sender = FakeSender(market)
    ns = f"agentrail:compute:test:{secrets.token_hex(4)}"
    w = Worker(
        WorkerConfig(CHAIN, MARKET, PROVIDER, {MODEL_NAME: PRICE}, 120, 900),
        models=load_manifest(),
        signer_key=SIGNER_KEY,
        chain=market,
        sender=sender,
        queue=JobQueue(redis, ns, claim_idle_ms=claim_idle_ms, max_deliveries=max_deliveries),
        store=JobStore(redis, ns),
        infer=infer,
    )
    return w, sender
