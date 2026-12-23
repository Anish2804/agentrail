"""Fixtures: a scriptable fake chain / node / sender, and REAL Postgres + Redis (isolated: database
`agentrail_test`, Redis DB 15). Without them the DB tests skip locally; CI sets
AGENTRAIL_REQUIRE_SERVICES=1."""

from __future__ import annotations

import asyncio
import itertools
import json
import os
import secrets
import subprocess
import sys
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from eth_account import Account
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from agentrail_facilitator.chain import Simulation
from agentrail_facilitator.config import Settings
from agentrail_facilitator.events import Events
from agentrail_facilitator.sender import BroadcastUncertainError, OnSigned, SendRejectedError, SentTx
from agentrail_facilitator.service import Facilitator, Metrics
from agentrail_facilitator.store import Store
from agentrail_shared import eip712
from agentrail_shared.evm import Receipt, keccak, to_hex
from agentrail_shared.metrics import Registry
from agentrail_shared.x402.models import FacilitatorRequest
from agentrail_shared.x402.payer import Authorization, eoa_signature, exact_payload

ROOT = Path(__file__).resolve().parents[3]
ASSET = "0x5991A2dF15A8F6A256D3Ec51E99254Cd3fb576A9"
PAY_TO = "0x00655EA989254C13e93C5a1F74C4636b5B9926B5"
CHAIN = 31337
NOW = 1_750_000_000
DB_BASE = os.environ.get(
    "DATABASE_URL", "postgresql+asyncpg://agentrail:agentrail_dev_only@127.0.0.1:15433/agentrail"
)
TEST_DB_URL = DB_BASE.rsplit("/", 1)[0] + "/agentrail_test"
REDIS_TEST_URL = os.environ.get("REDIS_URL", "redis://127.0.0.1:16380/0").rsplit("/", 1)[0] + "/15"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def settings(**over: Any) -> Settings:
    base: dict[str, Any] = {
        "rpc_url": "http://127.0.0.1:1",
        "chain_id": CHAIN,
        "private_key": "0x" + "ab" * 32,
        "database_url": TEST_DB_URL,
        "redis_url": REDIS_TEST_URL,
        "FACILITATOR_ASSETS": json.dumps([{"address": ASSET, "name": "USDC", "version": "2"}]),
        "receipt_timeout_s": 2.0,
    }
    return Settings(**(base | over))


# ---------------------------------------------------------------------------------------------- fakes


@dataclass
class FakeChain:
    chain_id: int = CHAIN
    ts: int = NOW
    code: set[str] = field(default_factory=set)
    balances: dict[str, int] = field(default_factory=dict)
    used: set[tuple[str, str]] = field(default_factory=set)
    permit2_used: set[tuple[str, int]] = field(default_factory=set)
    allowances: dict[str, int] = field(default_factory=dict)
    sim: Simulation = field(default_factory=lambda: Simulation(True))
    used_logs: dict[tuple[str, str], str] = field(default_factory=dict)

    async def now(self) -> int:
        return self.ts

    async def has_code(self, address: str) -> bool:
        return address.lower() in self.code

    async def token_balance(self, token: str, owner: str) -> int:
        return self.balances.get(owner.lower(), 0)

    async def authorization_state(self, token: str, authorizer: str, nonce: bytes) -> bool:
        return (authorizer.lower(), to_hex(nonce)) in self.used

    async def permit2_allowance(self, token: str, owner: str) -> int:
        return self.allowances.get(owner.lower(), 0)

    async def permit2_nonce_used(self, owner: str, nonce: int) -> bool:
        return (owner.lower(), nonce) in self.permit2_used

    async def simulate(self, to: str, data: bytes) -> Simulation:
        return self.sim

    async def authorization_used_tx(
        self, token: str, authorizer: str, nonce: bytes, from_block: int
    ) -> str | None:
        return self.used_logs.get((authorizer.lower(), to_hex(nonce)))


@dataclass
class FakeNode:
    receipts: dict[str, Receipt] = field(default_factory=dict)
    known: set[str] = field(default_factory=set)
    head: int = 101
    fork: int = 0

    async def receipt(self, tx_hash: str) -> Receipt | None:
        return self.receipts.get(tx_hash)

    async def transaction(self, tx_hash: str) -> Mapping[str, Any] | None:
        return {"hash": tx_hash} if tx_hash in self.known else None

    async def block_number(self) -> int:
        return self.head

    async def latest_block(self) -> Mapping[str, Any]:
        return {"number": hex(self.head), "hash": f"{self.fork}:{self.head}"}

    async def block_hash(self, number: int) -> str | None:
        return f"{self.fork}:{number}" if number <= self.head else None

    def reorg(self, *dropped: str, head: int = 101) -> None:
        """Another branch without the dropped transactions."""
        self.fork, self.head = self.fork + 1, head
        for h in dropped:
            self.receipts.pop(h, None)
            self.known.discard(h)

    async def chain_id(self) -> int:
        return CHAIN

    async def balance(self, address: str) -> int:
        return 10**18

    def mine(self, tx_hash: str, status: int = 1) -> None:
        self.receipts[tx_hash] = Receipt(tx_hash, status, 101, 80_000, ())


Outcome = str | Exception
"""'mine' (success receipt at once), 'revert', 'pending' (node knows it, never mined), 'drop' (node forgets
it), or an exception to raise (SendRejectedError / BroadcastUncertainError)."""


@dataclass
class FakeSender:
    node: FakeNode
    chain: FakeChain
    outcomes: list[Outcome] = field(default_factory=list)
    sent: list[tuple[str, SentTx]] = field(default_factory=list)
    on_mine: Callable[[], None] | None = None
    after_send: Callable[[], None] | None = None
    _n: itertools.count[int] = field(default_factory=itertools.count)

    @property
    def address(self) -> str:
        return "0x" + "fa" * 20

    async def _go(self, kind: str, nonce: int, fee: int, on_signed: OnSigned) -> SentTx:
        outcome: Outcome = self.outcomes.pop(0) if self.outcomes else "mine"
        if isinstance(outcome, SendRejectedError):
            raise outcome
        tx = SentTx(to_hex(keccak(b"tx%d" % next(self._n))), nonce, fee, fee // 2)
        await on_signed(tx)
        self.sent.append((kind, tx))
        if isinstance(outcome, BroadcastUncertainError):
            raise outcome
        if outcome != "drop":
            self.node.known.add(tx.hash)
        if outcome == "mine":
            self.node.mine(tx.hash)
            if self.on_mine is not None:
                self.on_mine()
        elif outcome == "revert":
            self.node.mine(tx.hash, 0)
        if self.after_send is not None:
            self.after_send()
        return tx

    async def send(self, to: str, data: bytes, on_signed: OnSigned) -> SentTx:
        return await self._go("send", len(self.sent), 2 * 10**9, on_signed)

    async def replace(
        self, to: str, data: bytes, *, nonce: int, prev_max_fee: int, prev_priority: int, on_signed: OnSigned
    ) -> SentTx:
        return await self._go("replace", nonce, prev_max_fee * 1125 // 1000, on_signed)


# ---------------------------------------------------------------------------------------------- payments


@dataclass(frozen=True)
class Payer:
    key: bytes

    @property
    def address(self) -> str:
        return str(Account.from_key(self.key).address)


def new_payer() -> Payer:
    return Payer(secrets.token_bytes(32))


def eip3009_request(
    payer: Payer,
    *,
    value: int = 10_000,
    to: str = PAY_TO,
    amount: int | None = None,
    valid_after: int = NOW - 60,
    valid_before: int = NOW + 50,
    nonce: bytes | None = None,
    timeout: int = 60,
    sign_value: int | None = None,
) -> FacilitatorRequest:
    auth = Authorization(
        payer.address, to, value, valid_after, valid_before, nonce or secrets.token_bytes(32)
    )
    signed = Authorization(auth.from_, auth.to, sign_value or value, valid_after, valid_before, auth.nonce)
    ds = eip712.domain_separator("USDC", "2", CHAIN, ASSET)
    sig = eoa_signature(private_key=payer.key, auth=signed, token_domain_separator=ds)
    req_ = {
        "scheme": "exact",
        "network": f"eip155:{CHAIN}",
        "amount": str(amount if amount is not None else value),
        "asset": ASSET,
        "payTo": PAY_TO,
        "maxTimeoutSeconds": timeout,
        "extra": {"name": "USDC", "version": "2"},
    }
    return FacilitatorRequest.model_validate(
        {
            "x402Version": 2,
            "paymentPayload": {
                "x402Version": 2,
                "accepted": req_,
                "payload": exact_payload(auth, sig).wire(),
            },
            "paymentRequirements": req_,
        }
    )


# ---------------------------------------------------------------------------------------------- real services


def _require() -> bool:
    return os.environ.get("AGENTRAIL_REQUIRE_SERVICES") == "1"


@pytest.fixture(scope="session")
def migrated_db() -> str:
    """Create `agentrail_test` if needed and migrate it (Alembic, as in production)."""

    async def ensure() -> None:
        admin = create_async_engine(DB_BASE, isolation_level="AUTOCOMMIT")
        try:
            async with admin.connect() as c:
                exists = await c.scalar(text("SELECT 1 FROM pg_database WHERE datname = 'agentrail_test'"))
                if not exists:
                    await c.execute(text("CREATE DATABASE agentrail_test"))
        finally:
            await admin.dispose()

    try:
        asyncio.run(ensure())
    except (OSError, ConnectionError, RedisConnectionError) as e:
        if _require():
            raise
        pytest.skip(f"Postgres not available ({type(e).__name__})")
    subprocess.run(  # noqa: S603  (fixed argv, no external input)
        [
            sys.executable,
            "-m",
            "alembic",
            "-c",
            str(ROOT / "infra/migrations/alembic.ini"),
            "upgrade",
            "head",
        ],
        check=True,
        env={**os.environ, "DATABASE_URL": TEST_DB_URL},
        capture_output=True,
    )
    return TEST_DB_URL


@pytest.fixture
async def engine(migrated_db: str) -> AsyncIterator[AsyncEngine]:
    eng = create_async_engine(migrated_db, pool_size=20, max_overflow=20)
    async with eng.begin() as c:
        await c.execute(text("TRUNCATE x402_payments"))
    yield eng
    await eng.dispose()


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    r = Redis.from_url(REDIS_TEST_URL)
    try:
        await r.flushdb()
    except (OSError, ConnectionError, RedisConnectionError) as e:
        if _require():
            raise
        pytest.skip(f"Redis not available ({type(e).__name__})")
    yield r
    await r.aclose()


@dataclass
class World:
    f: Facilitator
    chain: FakeChain
    node: FakeNode
    sender: FakeSender
    store: Store
    redis: Redis


@pytest.fixture
async def world(engine: AsyncEngine, redis: Redis) -> World:
    chain, node = FakeChain(), FakeNode()
    sender = FakeSender(node, chain)
    store = Store(engine)
    f = Facilitator(
        settings(),
        chain,
        rpc=node,
        store=store,
        sender=sender,
        events=Events(redis),
        metrics=Metrics(Registry()),
    )
    return World(f, chain, node, sender, store, redis)
