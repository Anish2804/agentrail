from __future__ import annotations

import asyncio
import json
import os
import random
import subprocess
import sys
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from indexer_testkit import (
    ALICE,
    BOB,
    ENTRY,
    FACTORY,
    GUARD,
    MARKET,
    OUTPUT,
    PASSKEY,
    PAYMASTER,
    PROVIDER,
    SESSIONS,
    SIGNER,
    SOURCES,
    START,
    STRANGER,
    T0,
    TOKEN,
    Emit,
    FakeChain,
    account,
    addr,
    cap,
    challenged,
    created,
    finalized,
    market,
    paused,
    revoked,
    session,
    slashed,
    submitted,
    transfer,
    uninstalled,
    without,
)
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from agentrail_indexer.abi import load_events, topic
from agentrail_indexer.app import create_app, follow
from agentrail_indexer.chain import Header, Log, LogQuery, NotReadyError, RpcNode
from agentrail_indexer.indexer import Indexer, Metrics
from agentrail_indexer.main import main as cli
from agentrail_indexer.settings import Settings
from agentrail_indexer.sources import Sources
from agentrail_indexer.store import ConflictError, Store
from agentrail_shared.evm import Rpc, RpcError
from agentrail_shared.metrics import Registry

pytestmark = pytest.mark.anyio
ROOT = Path(__file__).resolve().parents[3]
CHAIN = 31337
DB_BASE = os.environ.get(
    "DATABASE_URL", "postgresql+asyncpg://agentrail:agentrail_dev_only@127.0.0.1:15433/agentrail"
)
DB = DB_BASE.rsplit("/", 1)[0] + "/agentrail_test"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="session")
def database() -> str:
    async def ensure() -> None:
        admin = create_async_engine(DB_BASE, isolation_level="AUTOCOMMIT")
        try:
            async with admin.connect() as c:
                if not await c.scalar(text("SELECT 1 FROM pg_database WHERE datname = 'agentrail_test'")):
                    await c.execute(text("CREATE DATABASE agentrail_test"))
        finally:
            await admin.dispose()

    try:
        asyncio.run(ensure())
    except OSError as e:
        if os.environ.get("AGENTRAIL_REQUIRE_SERVICES") == "1":
            raise
        pytest.skip(f"Postgres not available ({type(e).__name__})")
    ini = str(ROOT / "infra/migrations/alembic.ini")
    subprocess.run(  # noqa: S603  (fixed argv)
        [sys.executable, "-m", "alembic", "-c", ini, "upgrade", "head"],
        check=True,
        env={**os.environ, "DATABASE_URL": DB},
        capture_output=True,
    )
    return DB


@pytest.fixture
async def engine(database: str) -> AsyncIterator[AsyncEngine]:
    eng = create_async_engine(database)
    async with eng.begin() as c:
        await c.execute(text("TRUNCATE idx_state, idx_blocks, idx_events, idx_rollbacks"))
    yield eng
    await eng.dispose()


class World:
    def __init__(self, engine: AsyncEngine, sources: Sources = SOURCES, **opts: Any) -> None:
        self.chain = FakeChain()
        self.chain.mine_many(START - 1)
        self.store = Store(engine, CHAIN)
        self.ix = Indexer(self.chain, self.store, sources, metrics=Metrics(Registry()), **opts)
        app = create_app(self.store, self.ix, heartbeat_s=0.05)
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ix")

    async def sync(self) -> None:
        for _ in range(1000):
            if not await self.ix.step():
                return
        raise AssertionError("indexer does not settle")

    async def get(self, path: str, status: int = 200) -> Any:
        r = await self.http.get(path)
        assert r.status_code == status, r.text
        return r.json()

    async def job(self, job: int) -> Any:
        return await self.get(f"/v1/jobs/{MARKET}/{job}")


@pytest.fixture
async def w(engine: AsyncEngine) -> World:
    return World(engine)


async def dump(engine: AsyncEngine, chain_id: int = CHAIN) -> list[tuple[Any, ...]]:
    """The index without `seq` (which counts every write, so it differs between histories)."""
    async with engine.connect() as c:
        rows = await c.execute(
            text(
                "SELECT block_number, block_hash, log_index, tx_hash, address, contract, name, parties, "
                "job_id, args FROM idx_events WHERE chain_id = :c ORDER BY seq"
            ),
            {"c": chain_id},
        )
        return [tuple(r) for r in rows]


# ---------------------------------------------------------------------------------- read models


async def test_job_status_follows_every_path(w: World) -> None:
    w.chain.mine(market("ProviderRegistered", PROVIDER, SIGNER, 100_000_000))
    w.chain.mine(*(created(j) for j in range(1, 7)))
    w.chain.mine(*(submitted(j) for j in (2, 3, 4, 5)))
    w.chain.mine(finalized(3), challenged(4), challenged(5), market("JobReclaimed", 6, 250_000))
    w.chain.mine(*slashed(5))
    await w.sync()
    want = {1: "created", 2: "submitted", 3: "finalized", 4: "challenged", 5: "slashed", 6: "reclaimed"}
    listed = (await w.get("/v1/jobs"))["jobs"]
    assert {int(j["jobId"]): j["status"] for j in listed} == want
    assert [j["jobId"] for j in listed] == ["6", "5", "4", "3", "2", "1"]
    j5 = await w.job(5)
    assert (j5["challenger"], j5["bond"], j5["slashedAmount"], j5["outputHash"]) == (
        STRANGER,
        "250000",
        "375000",
        OUTPUT,
    )
    assert [e["name"] for e in j5["events"]] == [
        "JobCreated",
        "ReceiptSubmitted",
        "Challenged",
        "ProviderSlashed",
        "ChallengeResolved",
    ]
    assert j5["asOf"]["block"] == w.chain.head
    (p,) = (await w.get("/v1/providers"))["providers"]
    assert (p["jobs"], p["finalized"], p["slashed"], p["reclaimed"]) == (6, 1, 1, 1)
    assert (p["active"], p["signer"], p["earned"], p["slashedAmount"]) == (False, SIGNER, "247500", "375000")


async def test_a_false_challenge_ends_finalized_and_the_provider_can_come_back(w: World) -> None:
    w.chain.mine(market("ProviderRegistered", PROVIDER, SIGNER, 1), created(1), submitted(1), challenged(1))
    w.chain.mine(market("ChallengeResolved", 1, True, OUTPUT), finalized(1))
    w.chain.mine(market("ActiveSet", PROVIDER, False), market("SignerSet", PROVIDER, BOB))
    w.chain.mine(market("ActiveSet", PROVIDER, True))
    await w.sync()
    assert (await w.job(1))["status"] == "finalized"
    (p,) = (await w.get("/v1/providers"))["providers"]
    assert (p["active"], p["signer"], p["slashed"]) == (True, BOB, 0)


async def test_big_numbers_survive_json(w: World) -> None:
    big = (1 << 256) - 1
    w.chain.mine(created(big, price=10**30 + 1))
    await w.sync()
    job = await w.job(big)
    assert (job["jobId"], job["price"]) == (str(big), str(10**30 + 1))
    assert job["events"][0]["args"]["price"] == str(10**30 + 1)


async def test_round_amounts_are_plain_digits(w: World) -> None:
    w.chain.mine(market("ProviderRegistered", PROVIDER, SIGNER, 1), created(10, price=1_000_000))
    w.chain.mine(market("JobFinalized", 10, 1_000_000, 0))
    await w.sync()
    (job,) = (await w.get("/v1/jobs"))["jobs"]
    assert (job["jobId"], job["price"], job["collateral"]) == ("10", "1000000", "1500000")
    (p,) = (await w.get("/v1/providers"))["providers"]
    assert (p["earned"], p["slashedAmount"]) == ("1000000", "0")


async def test_account_view(w: World) -> None:
    w.chain.mine(account(ALICE, "t"), session(ALICE), cap(ALICE, 0), cap(ALICE, 9_000_000))
    await w.sync()
    a = await w.get(f"/v1/accounts/{ALICE.lower()}")
    assert (a["account"], a["paused"], a["caps"]) == (
        ALICE,
        False,
        [{"asset": TOKEN, "cap": "9000000", "hook": GUARD}],
    )
    (s,) = a["sessions"]
    assert (s["state"], s["signer"], s["config"]["dailyLimit"]) == ("active", SIGNER, "50000000")
    assert s["config"]["allow1271"] is True

    w.chain.mine(paused(ALICE, True))
    await w.sync()
    a = await w.get(f"/v1/accounts/{ALICE}")
    assert (a["paused"], a["sessions"][0]["state"]) == (True, "suspended")
    w.chain.mine(paused(ALICE, False), revoked(ALICE))
    await w.sync()
    a = await w.get(f"/v1/accounts/{ALICE}")
    assert (a["paused"], a["sessions"][0]["state"]) == (False, "revoked")
    w.chain.mine(session(ALICE, until=T0 + w.chain.head + 2, sid="0x" + "33" * 32))
    await w.sync()
    a = await w.get(f"/v1/accounts/{ALICE}")
    assert [(s["sessionId"], s["state"]) for s in a["sessions"]] == [("0x" + "33" * 32, "active")]
    w.chain.mine_many(3)
    await w.sync()
    assert (await w.get(f"/v1/accounts/{ALICE}"))["sessions"][0]["state"] == "expired"
    assert [x["account"] for x in (await w.get("/v1/accounts"))["accounts"]] == [ALICE]


async def test_uninstalling_a_module_ends_its_sessions_and_caps(w: World) -> None:
    w.chain.mine(account(ALICE), session(ALICE), cap(ALICE, 5), account(BOB), session(BOB), cap(BOB, 5))
    w.chain.mine(uninstalled(ALICE, SESSIONS), uninstalled(ALICE, GUARD, 4), uninstalled(BOB, addr(99)))
    await w.sync()
    a, b = [await w.get(f"/v1/accounts/{x}") for x in (ALICE, BOB)]
    assert (a["sessions"][0]["state"], a["caps"]) == ("revoked", [])
    assert (b["sessions"][0]["state"], len(b["caps"])) == ("active", 1)


async def test_only_events_about_known_accounts(w: World) -> None:
    w.chain.mine(transfer(BOB, ALICE, 1), paused(ALICE, True))  # before the account exists
    w.chain.mine(transfer(STRANGER, ALICE, 2, "t"), account(ALICE, "t"), transfer(ALICE, BOB, 3))
    w.chain.mine(transfer(BOB, STRANGER, 4), paused(BOB, True), paused(ALICE, False))
    op = ("0x" + "44" * 32, ALICE, PAYMASTER, 1, True, 5, 6)
    w.chain.mine(
        Emit(ENTRY, "EntryPoint", "UserOperationEvent", op),
        Emit(ENTRY, "EntryPoint", "UserOperationEvent", (op[0], BOB, *op[2:])),
    )
    await w.sync()
    ev = (await w.get(f"/v1/events?party={ALICE}"))["events"]
    got = [(e["name"], e["args"].get("amount") or e["args"].get("value")) for e in reversed(ev)]
    assert got == [
        ("Transfer", "2"),
        ("AccountCreated", None),
        ("Transfer", "3"),
        ("PausedSet", None),
        ("UserOperationEvent", None),
    ]
    assert (await w.get("/v1/events"))["events"] == ev


# ---------------------------------------------------------------------------------- reorgs


async def test_reorg_takes_a_finalized_job_back(w: World) -> None:
    w.chain.mine(created(1), submitted(1))
    w.chain.mine_many(2)
    w.chain.mine(finalized(1))
    await w.sync()
    assert (await w.job(1))["status"] == "finalized"
    w.chain.reorg(2)
    w.chain.mine_many(3)
    await w.sync()
    assert (await w.job(1))["status"] == "submitted"
    st = await w.get("/v1/status")
    assert st["lastRollback"]["reason"] == "reorg"
    assert (st["lastRollback"]["toBlock"], st["lastRollback"]["events"]) == (w.chain.head - 3, 1)
    assert st["asOf"]["hash"] == w.chain.headers[-1].hash


async def test_reorg_to_a_chain_that_is_not_longer(w: World) -> None:
    w.chain.mine(created(1))
    w.chain.mine_many(5)
    await w.sync()
    for shorter in (0, 2):  # same height, then two blocks less
        w.chain.reorg(3)
        w.chain.mine_many(3 - shorter)
        await w.sync()
        s = await w.store.state()
        assert s is not None
        assert (s.tip_number, s.tip_hash) == (w.chain.head, w.chain.headers[-1].hash)
    assert (await w.job(1))["status"] == "created"


async def test_a_lagging_node_is_not_a_reorg(w: World) -> None:
    w.chain.mine(created(1))
    w.chain.mine_many(5)
    await w.sync()
    w.chain.visible = w.chain.head - 3
    assert await w.ix.step() is False
    s = await w.store.state()
    assert s is not None
    assert s.tip_number == w.chain.head
    assert (await w.get("/v1/status"))["lastRollback"] is None


async def test_another_chain_starts_over(w: World) -> None:
    w.chain.mine(created(1))
    w.chain.mine_many(70)
    await w.sync()
    w.chain.headers, w.chain.salt = [], 9  # Anvil restarted: new genesis, shorter chain
    w.chain.mine_many(START + 1)
    w.chain.mine(created(2))
    await w.sync()
    assert [j["jobId"] for j in (await w.get("/v1/jobs"))["jobs"]] == ["2"]
    s = await w.store.state()
    assert s is not None
    assert s.genesis == w.chain.headers[0].hash
    assert (await w.get("/v1/status"))["lastRollback"]["reason"] == "reset"


async def test_a_public_node_without_the_first_blocks(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = World(engine, anchor=START)
    header = w.chain.header

    async def pruned(number: int | None) -> Header | None:
        if number is not None and number < START:
            raise RpcError(4444, "pruned history unavailable")
        return await header(number)

    monkeypatch.setattr(w.chain, "header", pruned)
    w.chain.mine(created(1))
    w.chain.mine_many(70)
    await w.sync()
    assert [j["jobId"] for j in (await w.get("/v1/jobs"))["jobs"]] == ["1"]
    s = await w.store.state()
    assert s is not None
    assert (s.tip_number, s.genesis) == (w.chain.head, w.chain.headers[START].hash)


async def test_random_reorgs_end_like_a_fresh_index(engine: AsyncEngine) -> None:
    """After any history of reorgs the index equals one built from the final chain alone, and one built in
    ranges equals one built block by block."""
    rng = random.Random(8)  # noqa: S311
    for round_ in range(6):
        async with engine.begin() as c:
            await c.execute(text("TRUNCATE idx_state, idx_blocks, idx_events, idx_rollbacks"))
        w = World(engine, range_size=rng.randint(1, 9), tip_window=rng.randint(1, 12))
        job = 0
        people = [addr(0xF00 + i) for i in range(4)]
        for _ in range(25):
            for _ in range(rng.randint(1, 8)):
                job += 1
                who = rng.choice(people)
                pool = [
                    created(job),
                    submitted(max(job - 1, 1)),
                    account(who),
                    paused(who, rng.random() < 0.5),
                ]
                pool += [transfer(who, rng.choice(people), job), transfer(STRANGER, who, job), session(who)]
                w.chain.mine(*rng.sample(pool, rng.randint(0, 4)))
            if rng.random() < 0.5:
                w.chain.reorg(rng.randint(1, min(10, w.chain.head - 1)))
            for _ in range(rng.randint(0, 6)):
                await w.ix.step()
        w.chain.mine()
        await w.sync()
        followed = await dump(engine)
        assert followed, round_
        for opts in ({"tip_window": 1024}, {"tip_window": 1, "range_size": 7}):
            fresh = Store(engine, 84532)
            async with engine.begin() as c:
                await c.execute(text("DELETE FROM idx_state WHERE chain_id = 84532"))
                await c.execute(text("DELETE FROM idx_blocks WHERE chain_id = 84532"))
                await c.execute(text("DELETE FROM idx_events WHERE chain_id = 84532"))
            ix = Indexer(w.chain, fresh, SOURCES, metrics=Metrics(Registry()), **opts)
            while await ix.step():
                pass
            assert await dump(engine, 84532) == followed, (round_, opts)


async def test_a_reorg_during_a_range_read_is_not_stored(engine: AsyncEngine) -> None:
    w = World(engine, tip_window=2, range_size=50)
    w.chain.mine(created(1))
    w.chain.mine_many(10)
    await w.ix.step()  # create state

    def race() -> None:
        w.chain.on_logs = None
        w.chain.reorg(9)
        w.chain.mine(created(2))
        w.chain.mine_many(12)

    w.chain.on_logs = race
    with pytest.raises(NotReadyError):
        await w.ix.step()
    assert await dump(engine) == []
    await w.sync()
    assert sorted(j["jobId"] for j in (await w.get("/v1/jobs"))["jobs"]) == ["1", "2"]


async def test_a_reorg_below_the_tip_is_seen_when_far_behind(engine: AsyncEngine) -> None:
    w = World(engine, tip_window=3, range_size=50)
    w.chain.mine_many(5)
    w.chain.mine(created(1))
    await w.sync()
    w.chain.reorg(4)
    w.chain.mine_many(40)  # the replacement chain is already long: the next read is a range
    await w.sync()
    assert await dump(engine) == []
    assert (await w.get("/v1/status"))["lastRollback"]["events"] == 1


async def test_logs_of_another_fork_are_refused(engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch) -> None:
    """A load-balanced RPC endpoint can answer the headers from one node and the logs from another."""
    w = World(engine, tip_window=2, range_size=50)
    w.chain.mine(created(1))
    w.chain.mine_many(10)
    await w.ix.step()
    honest = w.chain.logs_in

    async def forked(first: int, last: int, q: LogQuery) -> list[Log]:
        return [replace(x, block_hash="0x" + "99" * 32) for x in await honest(first, last, q)]

    monkeypatch.setattr(w.chain, "logs_in", forked)
    with pytest.raises(NotReadyError, match="disagree"):
        await w.ix.step()
    assert await dump(engine) == []


async def test_bloom_filter_needs_the_address_and_every_topic() -> None:
    chain = FakeChain()
    chain.mine(transfer(BOB, STRANGER, 1))
    bloom = chain.headers[-1].bloom
    own, sent, received, _ops = SOURCES.account_queries([BOB])
    assert [q.may_match(bloom) for q in (own, sent, received)] == [False, True, True]  # no positions
    assert not any(q.may_match(bloom) for q in SOURCES.account_queries([ALICE]))


async def test_catching_up_reads_ranges_then_single_blocks(engine: AsyncEngine) -> None:
    w = World(engine, tip_window=5, range_size=20)
    w.chain.mine(account(ALICE))
    w.chain.mine_many(60)
    w.chain.mine(created(1), paused(ALICE, True))
    w.chain.mine_many(3)
    await w.sync()
    assert w.chain.calls[0] == "in"
    # the bloom filter spares every query of an empty block
    assert w.chain.calls.count("at") == 2
    assert (await w.get("/v1/status"))["lag"] == 0


# ---------------------------------------------------------------------------------- writers, config


async def test_two_indexers_cannot_interleave(w: World, engine: AsyncEngine) -> None:
    other = Indexer(w.chain, Store(engine, CHAIN), SOURCES, metrics=Metrics(Registry()))
    w.chain.mine(created(1))
    await w.sync()
    stale = await w.store.state()
    assert stale is not None
    w.chain.mine(created(2))
    await other.step()
    with pytest.raises(ConflictError):
        await w.store.append(stale, [w.chain.headers[-1]], [], w.chain.head)
    with pytest.raises(ConflictError):
        await w.store.rollback(stale, START)
    await w.sync()
    assert len((await w.get("/v1/jobs"))["jobs"]) == 2


async def test_new_sources_rebuild_the_index(w: World, engine: AsyncEngine) -> None:
    second = addr(0xBEEF)
    w.chain.mine(created(1), Emit(second, "ComputeMarketplace", "JobReclaimed", (1, 5)))
    await w.sync()
    more = without(SOURCES, marketplace=(MARKET, second))
    ix = Indexer(w.chain, w.store, more, metrics=Metrics(Registry()))
    while await ix.step():
        pass
    names = [(e["address"], e["name"]) for e in (await w.get("/v1/events"))["events"]]
    assert names == [(second, "JobReclaimed"), (MARKET, "JobCreated")]
    assert (await w.get("/v1/status"))["lastRollback"]["reason"] == "sources"


async def test_the_loop_survives_a_failing_node(w: World) -> None:
    w.chain.mine(created(1))
    stop = asyncio.Event()
    left = 3

    def boom() -> None:
        nonlocal left
        if left:
            left -= 1
            raise httpx.ConnectError("node down")

    w.chain.on_logs = boom
    task = asyncio.create_task(w.ix.run(stop, 0.01))
    async with asyncio.timeout(5):
        while not (s := await w.store.state()) or s.tip_number < w.chain.head:
            await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    assert (await w.get("/health"))["synced"] is True
    stop.set()
    await task
    assert w.ix.metrics.errors.get({"kind": "error"}) == 3
    assert "agentrail_indexer_lag_blocks 0" in (await w.http.get("/metrics")).text


def test_sources() -> None:
    dep = json.loads((ROOT / "packages/contracts/deployments/84532.json").read_text())
    assert len(Sources.from_deployment(dep).session_validator) == 1
    dep["sessionValidatorX402"] = addr(77)  # deployments before Phase 10 had a second one (ADR-036)
    s = Sources.from_deployment(dep, [MARKET])
    assert len(s.session_validator) == 2
    assert s.start_block == dep["deployedAtBlock"]
    assert s.fingerprint() != Sources.from_deployment(dep).fingerprint()
    assert Sources.model_validate_json(s.model_dump_json()).fingerprint() == s.fingerprint()
    with pytest.raises(ValidationError):
        without(SOURCES, token=("0x12",))
    many = [addr(i) for i in range(1, 402)]
    assert len(SOURCES.account_queries(many)) == 3 * 4  # own events, transfers from and to, UserOps


def test_settings_and_cli(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    cli(["sources", "--deployment", str(ROOT / "packages/contracts/deployments/84532.json")])
    printed = capsys.readouterr().out
    for k, v in {"RPC_URL": "http://x", "DATABASE_URL": DB, "SOURCES": printed, "CHAIN_ID": "84532"}.items():
        monkeypatch.setenv(f"INDEXER_{k}", v)
    assert Settings().sources.marketplace == ()  # type: ignore[call-arg]
    monkeypatch.setenv("INDEXER_CHAIN_ID", "1")
    with pytest.raises(ValidationError, match="84532"):
        Settings()  # type: ignore[call-arg]


def test_event_topics_match_the_published_ones() -> None:
    """ERC-20 Transfer and EntryPoint v0.7 UserOperationEvent, as seen on every block explorer."""
    assert topic("Token", "Transfer") == "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
    want = "0x49628fd1471006c1482da88028e9ce4dbb080b815c9b0344d39e5a8e6ec1419f"
    assert topic("EntryPoint", "UserOperationEvent") == want
    with pytest.raises(ValueError, match="topics"):
        load_events()["Token"][topic("Token", "Transfer")].decode(["0x" + "00" * 32], b"")


async def test_rpc_node_parses_and_refuses_removed_logs() -> None:
    log = {
        "address": MARKET.lower(),
        "topics": ["0x" + "AB" * 32],
        "data": "0x",
        "blockNumber": "0x5",
        "blockHash": "0x05",
        "transactionHash": "0x06",
        "logIndex": "0x1",
        "removed": False,
    }
    block = {"number": "0x5", "hash": "0x05", "parentHash": "0x04", "timestamp": "0x9", "logsBloom": "0x0"}
    sent: list[Any] = []

    def answer(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        sent.append(body)
        result: Any = [log] if body["method"] == "eth_getLogs" else block
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    node = RpcNode(Rpc("http://node", client=httpx.AsyncClient(transport=httpx.MockTransport(answer))))
    q = LogQuery((MARKET,), (("0xaa",), None))
    (x,) = await node.logs_at("0x05", q)
    assert (x.block_number, x.log_index, x.topics) == (5, 1, ("0x" + "ab" * 32,))
    assert sent[-1]["params"] == [{"blockHash": "0x05", "address": [MARKET], "topics": [["0xaa"], None]}]
    await node.logs_in(1, 16, q)
    assert (sent[-1]["params"][0]["fromBlock"], sent[-1]["params"][0]["toBlock"]) == ("0x1", "0x10")
    h = await node.header(None)
    assert h is not None
    assert (h.number, sent[-1]["params"]) == (5, ["latest", False])
    log["removed"] = True
    with pytest.raises(NotReadyError):
        await node.logs_in(1, 2, q)


# ---------------------------------------------------------------------------------- API, stream


async def test_api_validates_and_pages(w: World) -> None:
    assert (await w.get("/v1/status", 503))["detail"] == "nothing indexed yet"
    await w.get("/health", 503)
    w.chain.mine(*(created(j, buyer=ALICE if j % 2 else BOB) for j in range(1, 8)))
    await w.sync()
    first = (await w.get("/v1/jobs?limit=3"))["jobs"]
    rest = (await w.get(f"/v1/jobs?before={first[-1]['seq']}"))["jobs"]
    assert [j["jobId"] for j in first + rest] == [str(j) for j in range(7, 0, -1)]
    assert len((await w.get(f"/v1/jobs?buyer={BOB}&status=created"))["jobs"]) == 3
    assert (await w.get(f"/v1/jobs?provider={PASSKEY}"))["jobs"] == []
    assert (await w.get("/v1/events?contract=Token"))["events"] == []
    assert len((await w.get("/v1/events?name=JobCreated&limit=2"))["events"]) == 2
    for bad in ("/v1/jobs?limit=0", "/v1/jobs?limit=201", "/v1/jobs?status=x", "/v1/events?before=0"):
        await w.get(bad, 422)
    for bad in (
        "/v1/jobs?buyer=0x1",
        "/v1/accounts/abc",
        f"/v1/jobs/{MARKET}/-1",
        f"/v1/jobs/{MARKET}/{1 << 256}",
    ):
        await w.get(bad, 400)
    for missing in (f"/v1/jobs/{MARKET}/99", f"/v1/jobs/{FACTORY}/1", f"/v1/accounts/{BOB}"):
        await w.get(missing, 404)


def parse(message: str) -> tuple[str, dict[str, Any]]:
    lines = dict(x.split(": ", 1) for x in message.strip().split("\n"))
    data = json.loads(lines["data"])
    if lines["event"] != "tip":
        assert data["seq"] == int(lines["id"])
    return lines["event"], data


async def take(stream: AsyncIterator[str], until_tip: int) -> list[tuple[str, dict[str, Any]]]:
    out = []
    async with asyncio.timeout(10):
        async for m in stream:
            if m.startswith(":"):
                continue
            out.append(parse(m))
            if out[-1][0] == "tip" and out[-1][1]["block"] == until_tip:
                return out
    raise AssertionError("stream ended")


async def test_stream_applies_to_the_same_state_as_the_index(w: World) -> None:
    """A client that drops events above `toBlock` always has the index's events."""
    w.chain.mine(created(1))
    await w.sync()
    start = await w.get("/v1/events")
    mine = {e["seq"]: e for e in start["events"]}
    stream = follow(w.store, w.ix, start["cursor"], heartbeat_s=5)
    script: list[Callable[[], object]] = [
        lambda: w.chain.mine(submitted(1)),
        lambda: w.chain.mine(finalized(1)),
        lambda: w.chain.reorg(4),
    ]
    kinds = []
    for change in script:
        change()
        w.chain.mine_many(3)
        await w.sync()
        for kind, data in await take(stream, w.chain.head):
            kinds.append(kind)
            if kind == "event":
                mine[data["seq"]] = data
            elif kind == "rollback":
                mine = {k: e for k, e in mine.items() if e["block"] <= data["toBlock"]}
        truth = (await w.get("/v1/events"))["events"]
        assert sorted(mine.values(), key=lambda e: -e["seq"]) == truth
    assert kinds.count("rollback") == 1
    assert kinds.count("event") == 2


async def test_stream_resumes_filters_and_wakes_on_writes(w: World) -> None:
    w.chain.mine(account(ALICE), created(1), transfer(ALICE, BOB, 5), created(2, buyer=BOB))
    await w.sync()
    every = await take(follow(w.store, w.ix, 0), w.chain.head)
    assert [d.get("name") for _, d in every[:-1]] == [
        "AccountCreated",
        "JobCreated",
        "Transfer",
        "JobCreated",
    ]
    seqs = [d["seq"] for _, d in every[:-1]]
    resumed = await take(follow(w.store, w.ix, seqs[1]), w.chain.head)
    assert [d["seq"] for _, d in resumed[:-1]] == seqs[2:]
    only = await take(follow(w.store, w.ix, 0, party=ALICE, contract="ComputeMarketplace"), w.chain.head)
    assert [d["args"]["jobId"] for _, d in only[:-1]] == ["1"]
    live = follow(w.store, w.ix, None, party=BOB, heartbeat_s=30)
    assert [k for k, _ in await take(live, w.chain.head)] == ["tip"]
    w.chain.mine(submitted(1), transfer(STRANGER, ALICE, 1))
    w.chain.reorg(0)
    waiting = asyncio.create_task(take(live, w.chain.head))
    await asyncio.sleep(0.05)
    await w.sync()
    assert [k for k, _ in await waiting] == ["tip"]  # woken by the write, long before the heartbeat


async def test_stream_tells_a_client_from_a_deleted_database_to_start_over(w: World) -> None:
    w.chain.mine(created(1))
    await w.sync()
    got = await take(follow(w.store, w.ix, (1 << 63) - 1), w.chain.head)
    assert [k for k, _ in got] == ["rollback", "event", "tip"]
    assert got[0][1]["toBlock"] == -1


async def test_stream_refuses_bad_input(w: World) -> None:
    w.chain.mine(created(1), created(2))
    await w.sync()
    await w.get("/v1/stream?party=nope", 400)
    r = await w.http.get("/v1/stream", headers={"last-event-id": "x"})
    assert r.status_code == 400
