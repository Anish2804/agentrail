"""Worker core: quotes, intake checks, execution + receipts, recovery, retries, takeover, settlement."""

from __future__ import annotations

import asyncio
import base64
import json
from dataclasses import replace

import httpx
import pytest
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from worker_testkit import (
    BUYER,
    CHAIN,
    MARKET,
    MODEL_NAME,
    PRICE,
    PROVIDER,
    SIGNER,
    WINDOW,
    FakeMarketplace,
    anyio_backend,
    make_worker,
    model,
    redis,
)

from agentrail_shared.compute import Job, Status, input_hash, output_hash, quote_signer
from agentrail_shared.evm import hex_to_bytes, same_address, to_hex
from agentrail_worker.app import create_app
from agentrail_worker.jobs import JobState
from agentrail_worker.models import Model
from agentrail_worker.service import RefusedError, Worker
from agentrail_worker.settings import WorkerSettings

pytestmark = pytest.mark.anyio
__all__ = ["anyio_backend", "model", "redis"]  # fixtures from the kit
DATA = b"is this review positive? the parts arrived on time"


async def run_one(w: Worker, consumer: str = "c1") -> None:
    d = await w.queue.next(consumer, block_ms=100)
    assert d is not None
    await w.handle(d)


async def test_quote_is_signed_and_binds_the_request(redis: Redis) -> None:
    m = FakeMarketplace()
    w, _ = make_worker(redis, m)
    sq = await w.quote(BUYER, MODEL_NAME, DATA)
    assert same_address(quote_signer(sq, CHAIN, MARKET) or "", SIGNER)
    q = sq.quote
    assert same_address(q.buyer, BUYER)
    assert same_address(q.provider, PROVIDER)
    assert q.price == PRICE
    assert q.deadline == m.now_ + 900
    assert q.expiry == m.now_ + 120
    assert (await w.quote(BUYER, MODEL_NAME, DATA)).quote.nonce != q.nonce  # single-use quotes


@pytest.mark.parametrize(
    ("model_name", "data", "status"),
    [("nope@1", DATA, 404), (MODEL_NAME, b"", 413), (MODEL_NAME, b"x" * 4097, 413)],
)
async def test_quote_refusals(redis: Redis, model_name: str, data: bytes, status: int) -> None:
    w, _ = make_worker(redis, FakeMarketplace())
    with pytest.raises(RefusedError) as e:
        await w.quote(BUYER, model_name, data)
    assert e.value.status == status


async def test_no_quotes_while_inactive(redis: Redis) -> None:
    m = FakeMarketplace()
    m.provider_ = replace(m.provider_, active=False)
    w, _ = make_worker(redis, m)
    with pytest.raises(RefusedError, match="inactive"):
        await w.quote(BUYER, MODEL_NAME, DATA)


async def test_job_runs_receipt_verifies_and_settles(redis: Redis, model: Model) -> None:
    m = FakeMarketplace()
    w, sender = make_worker(redis, m)
    jid = m.create(DATA, model=model)
    assert await w.accept(jid, DATA) is JobState.QUEUED
    assert await w.accept(jid, DATA) is JobState.QUEUED  # idempotent
    await run_one(w)
    rec = await w.store.get(jid)
    assert rec is not None
    assert rec.state is JobState.SUBMITTED
    assert rec.output is not None
    assert json.loads(rec.output)["model"] == MODEL_NAME
    job = m.jobs[jid]
    assert job.status is Status.SUBMITTED
    assert job.output_hash == output_hash(rec.output)
    assert rec.output_hash == to_hex(job.output_hash)
    assert await w.queue.next("c1", block_ms=50) is None  # acked, and enqueued once
    assert await w.settle_once() == []  # challenge window open
    m.now_ += WINDOW
    assert await w.settle_once() == [jid]
    assert m.jobs[jid].status is Status.FINALIZED
    final = await w.store.get(jid)
    assert final is not None
    assert final.state is JobState.FINALIZED
    assert final.finalize_tx is not None
    assert sender.sent == [("submitReceipt", jid), ("finalize", jid)]


async def test_intake_checks_the_chain(redis: Redis, model: Model) -> None:
    m = FakeMarketplace()
    w, _ = make_worker(redis, m)
    cases: list[tuple[int, bytes, int]] = [
        (99, DATA, 404),  # no such job
        (m.create(DATA, model=model, provider="0x" + "11" * 20), DATA, 404),  # another provider's job
        (m.create(DATA, model=model), b"other input", 422),  # input does not match inputHash
    ]
    other = m.create(DATA, model=model)
    m.jobs[other] = replace(m.jobs[other], model_id=b"\x01" * 32)
    cases.append((other, DATA, 422))  # a model this worker does not run
    reclaimed = m.create(DATA, model=model)
    m.jobs[reclaimed] = m.jobs[reclaimed].__class__(
        **{**m.jobs[reclaimed].__dict__, "status": Status.RECLAIMED}
    )
    cases.append((reclaimed, DATA, 409))
    late = m.create(DATA, model=model, ttl=10)
    cases.append((late, DATA, 409))
    m.now_ += 10
    for jid, data, status in cases:
        with pytest.raises(RefusedError) as e:
            await w.accept(jid, data)
        assert e.value.status == status, jid
    assert await w.queue.next("c1", block_ms=50) is None


async def test_recovery_after_crash_uses_determinism(redis: Redis, model: Model) -> None:
    m = FakeMarketplace()
    w, sender = make_worker(redis, m)
    jid = m.create(DATA, model=model)
    await w.accept(jid, DATA)
    await run_one(w)
    first = await w.store.get(jid)
    assert first is not None
    # crash after the receipt transaction: the record is lost, the job is queued again
    await redis.delete(f"{w.store.ns}:job:{jid}", f"{w.queue.ns}:queued:{jid}")
    await w.queue.enqueue(jid, 600)
    await run_one(w)
    again = await w.store.get(jid)
    assert again is not None
    assert again.state is JobState.SUBMITTED
    assert again.output == first.output
    assert [s for s in sender.sent if s[0] == "submitReceipt"] == [
        ("submitReceipt", jid)
    ]  # no second receipt


async def test_recovery_refuses_a_different_on_chain_output(redis: Redis, model: Model) -> None:
    m = FakeMarketplace()
    w, _ = make_worker(redis, m)
    jid = m.create(DATA, model=model)
    await w.accept(jid, DATA)
    j = m.jobs[jid]
    m.jobs[jid] = replace(j, status=Status.SUBMITTED, output_hash=b"\x09" * 32)
    await run_one(w)
    rec = await w.store.get(jid)
    assert rec is not None
    assert rec.state is JobState.FAILED


async def test_failures_retry_then_dead_letter(redis: Redis, model: Model) -> None:
    m = FakeMarketplace()
    calls = 0

    async def broken(_m: Model, _d: bytes) -> bytes:
        nonlocal calls
        calls += 1
        raise RuntimeError("boom")

    w, sender = make_worker(redis, m, infer=broken, claim_idle_ms=50, max_deliveries=2)
    jid = m.create(DATA, model=model)
    await w.accept(jid, DATA)
    await run_one(w)  # attempt 1: left pending
    await asyncio.sleep(0.1)
    d = await w.queue.next("c2", block_ms=50)  # taken over after claim_idle_ms
    assert d is not None
    assert d.deliveries == 2
    await w.handle(d)  # attempt 2 = max: dead-lettered
    rec = await w.store.get(jid)
    assert rec is not None
    assert rec.state is JobState.FAILED
    assert calls == 2
    await asyncio.sleep(0.1)
    assert await w.queue.next("c3", block_ms=50) is None
    assert sender.sent == []


async def test_an_outage_does_not_use_up_the_attempts(redis: Redis, model: Model) -> None:
    """The node is away for longer than all attempts take, but not until the job's deadline (ADR-056)."""
    m = FakeMarketplace()
    w, sender = make_worker(redis, m, claim_idle_ms=30, max_deliveries=2)
    jid = m.create(DATA, model=model)
    await w.accept(jid, DATA)
    real, away = m.job, True

    async def job(job_id: int) -> Job:
        if away:
            raise httpx.ConnectError("node away")
        return await real(job_id)

    m.job = job  # type: ignore[method-assign]
    for _ in range(4):
        await run_one(w)
        await asyncio.sleep(0.05)
    away = False
    await run_one(w)
    assert m.jobs[jid].status is Status.SUBMITTED
    assert sender.sent == [("submitReceipt", jid)]


async def test_consumer_survives_a_redis_outage(
    redis: Redis, model: Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    m = FakeMarketplace()
    w, _ = make_worker(redis, m, claim_idle_ms=300)
    real, failures = w.queue.heartbeat, 2

    async def heartbeat(consumer: str) -> None:
        nonlocal failures
        if failures:
            failures -= 1
            raise RedisConnectionError("redis away")
        await real(consumer)

    monkeypatch.setattr(w.queue, "heartbeat", heartbeat)
    monkeypatch.setattr("agentrail_worker.service.CONSUMER_RETRY_S", 0.01, raising=False)
    stop = asyncio.Event()
    consumer = asyncio.create_task(w.consume("c1", stop))
    jid = m.create(DATA, model=model)
    await w.accept(jid, DATA)
    async with asyncio.timeout(20):
        while m.jobs[jid].status is not Status.SUBMITTED and not consumer.done():
            await asyncio.sleep(0.02)
    stop.set()
    await consumer
    assert m.jobs[jid].status is Status.SUBMITTED


async def test_receipt_dropped_by_a_reorg_is_sent_again(redis: Redis, model: Model) -> None:
    m = FakeMarketplace()
    w, sender = make_worker(redis, m)
    jid = m.create(DATA, model=model)
    created = m.jobs[jid]
    await w.accept(jid, DATA)
    await run_one(w)
    m.jobs[jid] = created  # the block with the receipt is gone
    assert await w.settle_once() == []
    await run_one(w)
    assert m.jobs[jid].status is Status.SUBMITTED
    m.now_ += WINDOW
    assert await w.settle_once() == [jid]
    assert sender.sent == [("submitReceipt", jid), ("submitReceipt", jid), ("finalize", jid)]


async def test_a_result_the_chain_does_not_know_is_not_served(redis: Redis, model: Model) -> None:
    """After a reorg a job id can belong to another job, whose buyer must not get the old answer."""
    m = FakeMarketplace()
    w, _ = make_worker(redis, m)
    jid = m.create(DATA, model=model)
    created = m.jobs[jid]
    await w.accept(jid, DATA)
    await run_one(w)
    m.now_ += WINDOW
    assert await w.settle_once() == [jid]
    other = DATA + b" but not the same"
    m.jobs[jid] = replace(created, input_hash=input_hash(other), deadline=m.now_ + 600)
    assert await w.accept(jid, other) is JobState.QUEUED
    rec = await w.store.get(jid)
    assert rec is not None
    assert (rec.output, rec.receipt_tx, rec.finalize_tx) == (None, None, None)
    await run_one(w)
    rec = await w.store.get(jid)
    assert rec is not None
    assert rec.output is not None
    assert m.jobs[jid].status is Status.SUBMITTED
    assert m.jobs[jid].output_hash == output_hash(rec.output)


async def test_finalize_dropped_by_a_reorg_is_sent_again(redis: Redis, model: Model) -> None:
    m = FakeMarketplace()
    w, sender = make_worker(redis, m)
    jid = m.create(DATA, model=model)
    await w.accept(jid, DATA)
    await run_one(w)
    submitted = m.jobs[jid]
    m.now_ += WINDOW
    assert await w.settle_once() == [jid]
    m.jobs[jid] = submitted
    assert await w.settle_once() == [jid]
    assert sender.sent == [("submitReceipt", jid), ("finalize", jid), ("finalize", jid)]
    assert await w.settle_once() == []
    assert await w.store.scheduled() != []  # still watched
    m.now_ += 3600
    assert await w.settle_once() == []
    assert await w.store.scheduled() == []


async def test_dead_consumer_is_taken_over_but_live_one_is_not(redis: Redis, model: Model) -> None:
    m = FakeMarketplace()
    w, _ = make_worker(redis, m, claim_idle_ms=150)
    a, b = m.create(DATA, model=model), m.create(DATA + b"!", model=model)
    await w.accept(a, DATA)
    await w.accept(b, DATA + b"!")
    da = await w.queue.next("alive", block_ms=50)
    db = await w.queue.next("dead", block_ms=50)
    assert da is not None
    assert db is not None
    for _ in range(4):  # "alive" keeps its job's heartbeat; "dead" stopped
        await asyncio.sleep(0.06)
        await w.queue.touch("alive", da.entry_id)
    got = await w.queue.next("rescuer", block_ms=50)
    assert got is not None
    assert got.job_id == db.job_id
    assert await w.queue.next("rescuer", block_ms=50) is None


async def test_http_api(redis: Redis, model: Model) -> None:
    m = FakeMarketplace()
    w, _ = make_worker(redis, m)
    await w.queue.ensure_group()
    transport = httpx.ASGITransport(app=create_app(w))
    async with httpx.AsyncClient(transport=transport, base_url="http://worker") as c:
        cat = (await c.get("/v1/models")).json()
        assert cat["models"][0]["modelId"] == model.model_id_hex
        assert cat["models"][0]["price"] == PRICE
        b64 = base64.b64encode(DATA).decode()
        r = await c.post("/v1/quotes", json={"buyer": BUYER, "model": MODEL_NAME, "input": b64})
        assert r.status_code == 200
        assert r.json()["quote"]["inputHash"] == to_hex(hex_to_bytes(r.json()["quote"]["inputHash"]))
        assert (
            await c.post("/v1/quotes", json={"buyer": BUYER, "model": MODEL_NAME, "input": "**"})
        ).status_code == 400
        assert (
            await c.post("/v1/quotes", json={"buyer": "0x1", "model": MODEL_NAME, "input": b64})
        ).status_code == 422
        jid = m.create(DATA, model=model)
        r = await c.post("/v1/jobs", json={"jobId": jid, "input": b64})
        assert r.status_code == 202
        assert r.json()["state"] == "queued"
        bad = base64.b64encode(b"tampered").decode()
        assert (await c.post("/v1/jobs", json={"jobId": jid, "input": bad})).status_code == 422
        await run_one(w)
        got = (await c.get(f"/v1/jobs/{jid}")).json()
        assert got["state"] == "submitted"
        assert to_hex(output_hash(base64.b64decode(got["output"]))) == got["outputHash"]
        assert (await c.get("/v1/jobs/12345")).status_code == 404
        health = (await c.get("/health")).json()
        assert health["ok"] is True


def settings(**over: str) -> WorkerSettings:
    base = {
        "rpc_url": "http://rpc",
        "chain_id": "31337",
        "marketplace": MARKET,
        "provider": PROVIDER,
        "signer_key": "0x" + "11" * 32,
        "relayer_key": "0x" + "12" * 32,
        "redis_url": "redis://r",
        "prices": '{"m": 1}',
    }
    return WorkerSettings.model_validate(base | over)


def test_settings_namespace_is_per_provider() -> None:
    assert settings().namespace() != settings(provider=BUYER).namespace()
    assert settings().cheat_mode == "off"


@pytest.mark.parametrize(
    "bad",
    [
        {"chain_id": "8453"},
        {"verifiers": '["ftp://v"]'},
        {"verifiers": "{}"},
        {"cheat_mode": "sometimes"},
        {"cheat_rate": "1.1"},
    ],
)
def test_settings_refuse(bad: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="validation error"):
        settings(**bad)
