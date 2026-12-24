"""Worker test kit.

Real Redis (lite stack, DB 13; skipped without it unless AGENTRAIL_REQUIRE_SERVICES=1) and a
FakeMarketplace that enforces receipts, settlement and disputes like ComputeMarketplace (signatures included),
driven through a FakeSender that decodes the worker's calldata.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace

import httpx
import pytest
from eth_account import Account
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from agentrail_shared.compute import (
    Challenge,
    DisputeParams,
    Job,
    Provider,
    Status,
    attestation_digest,
    input_hash,
    receipt_digest,
)
from agentrail_shared.disputes import Disputes
from agentrail_shared.evm import Receipt, abi_decode, recover_digest, same_address, selector
from agentrail_worker.container import process_sandbox
from agentrail_worker.jobs import JobStore
from agentrail_worker.models import Model, load_manifest
from agentrail_worker.queue import JobQueue
from agentrail_worker.service import Worker, WorkerConfig
from agentrail_worker.tx import TxError

REDIS_URL = os.environ.get("REDIS_URL", "redis://127.0.0.1:16380/0").rsplit("/", 1)[0] + "/13"
CHAIN = 31337
MARKET = "0x2e234DAe75C793f67A35089C9d99245E1C58470b"
PROVIDER = "0x9B78803558F9Ea56F4f0a966322C8dD9B2fBebc0"
USDC = "0x0000000000000000000000000000000000005dc0"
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
        self.dispute = DisputeParams(600, 10_000, 5_000, 5_000, 2, 100_000)
        self.challenges: dict[int, Challenge] = {}
        self.verifiers: set[str] = set()
        self.balances: dict[str, int] = {}
        self.allowances: dict[str, int] = {}
        self.credits: dict[str, int] = {}

    async def dispute_params(self) -> DisputeParams:
        return self.dispute

    async def challenge(self, job_id: int) -> Challenge:
        return self.challenges.get(job_id) or Challenge("0x" + "00" * 20, 0, 0, 0, 0)

    async def challenge_bond(self, job_id: int) -> int:
        return max(self.jobs[job_id].price, self.dispute.min_challenge_bond)

    async def is_verifier(self, account: str) -> bool:
        return account.lower() in self.verifiers

    async def claimable(self, account: str) -> int:
        return self.credits.get(account.lower(), 0)

    async def token(self) -> str:
        return USDC

    async def token_balance(self, account: str) -> int:
        return self.balances.get(account.lower(), 0)

    async def token_allowance(self, owner: str) -> int:
        return self.allowances.get(owner.lower(), 0)

    def credit(self, account: str, amount: int) -> None:
        self.credits[account.lower()] = self.credits.get(account.lower(), 0) + amount

    def do_challenge(self, jid: int, who: str) -> None:
        j, me = self.jobs[jid], who.lower()
        if j.status is not Status.SUBMITTED or self.now_ >= j.finalize_after:
            raise TxError("challenge reverted")
        bond = max(j.price, self.dispute.min_challenge_bond)
        from_credit = min(self.credits.get(me, 0), bond)
        need = bond - from_credit
        if self.allowances.get(me, 0) < need or self.balances.get(me, 0) < need:
            raise TxError("transferFrom reverted")
        self.credits[me] = self.credits.get(me, 0) - from_credit
        self.allowances[me] = self.allowances.get(me, 0) - need
        self.balances[me] = self.balances.get(me, 0) - need
        self.jobs[jid] = replace(j, status=Status.CHALLENGED)
        self.challenges[jid] = Challenge(who, bond, self.now_ + self.dispute.verdict_window, 5_000, 5_000)

    def do_resolve(self, jid: int, out_h: bytes, verifiers: list[str], sigs: list[bytes]) -> None:
        j, c = self.jobs[jid], self.challenges.get(jid)
        if j.status is not Status.CHALLENGED or c is None or self.now_ > c.verdict_deadline:
            raise TxError("resolveChallenge reverted")
        if len(verifiers) != len(sigs) or len(sigs) < self.dispute.threshold:
            raise TxError("NotEnoughAttestations")
        d = attestation_digest(jid, j.output_hash, out_h, chain_id=CHAIN, marketplace=MARKET)
        prev = 0
        for v, sig in zip(verifiers, sigs, strict=True):
            if int(v, 16) <= prev or v.lower() not in self.verifiers:
                raise TxError("UnsortedVerifiers or NotVerifier")
            prev = int(v, 16)
            if not same_address(recover_digest(d, sig) or "", v):
                raise TxError("InvalidSignature")
        if out_h == j.output_hash:
            self.credit(j.provider, c.bond // 2 + j.price)
            self.jobs[jid] = replace(j, status=Status.FINALIZED)
        else:
            self.credit(c.challenger, c.bond + j.collateral // 2)
            self.credit(j.buyer, j.price)
            self.jobs[jid] = replace(j, status=Status.SLASHED)
            self.provider_ = replace(self.provider_, active=False)

    def do_expire(self, jid: int) -> None:
        j, c = self.jobs[jid], self.challenges.get(jid)
        if j.status is not Status.CHALLENGED or c is None or self.now_ <= c.verdict_deadline:
            raise TxError("expireChallenge reverted")
        self.credit(c.challenger, c.bond)
        self.jobs[jid] = replace(j, status=Status.FINALIZED)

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
            PRICE * 3 // 2,
            0,
            self.now_ + ttl,
            0,
            Status.CREATED,
        )
        return jid


class FakeSender:
    def __init__(self, market: FakeMarketplace, address: str = "0x" + "00" * 19 + "aa") -> None:
        self.m = market
        self.address = address
        self.sent: list[tuple[str, int]] = []

    async def send(self, to: str, data: bytes) -> Receipt:
        sel, args = data[:4], data[4:]
        if sel == selector("approve(address,uint256)"):
            spender, amount = abi_decode(["address", "uint256"], args)
            assert same_address(to, USDC)
            assert same_address(spender, MARKET)
            self.m.allowances[self.address.lower()] = amount
            self.sent.append(("approve", amount))
            return Receipt("0x" + secrets.token_hex(32), 1, 1, 21_000, ())
        assert same_address(to, MARKET)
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
        elif sel == selector("challenge(uint256)"):
            (jid,) = abi_decode(["uint256"], args)
            self.m.do_challenge(jid, self.address)
            self.sent.append(("challenge", jid))
        elif sel == selector("resolveChallenge(uint256,bytes32,address[],bytes[])"):
            jid, out_h, verifiers, sigs = abi_decode(["uint256", "bytes32", "address[]", "bytes[]"], args)
            self.m.do_resolve(jid, out_h, list(verifiers), list(sigs))
            self.sent.append(("resolveChallenge", jid))
        elif sel == selector("expireChallenge(uint256)"):
            (jid,) = abi_decode(["uint256"], args)
            self.m.do_expire(jid)
            self.sent.append(("expireChallenge", jid))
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
    infer: Callable[[Model, bytes], Awaitable[bytes]] = process_sandbox,
    claim_idle_ms: int = 30_000,
    max_deliveries: int = 3,
    http: httpx.AsyncClient | None = None,
    verifiers: tuple[str, ...] = (),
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
        disputes=Disputes(market, http or httpx.AsyncClient(), verifiers, chain_id=CHAIN, marketplace=MARKET),
    )
    return w, sender
