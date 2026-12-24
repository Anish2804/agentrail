"""Verifier, challenger bot and the worker's defence, against the FakeMarketplace of the worker test kit."""

from __future__ import annotations

import base64
import secrets
from collections.abc import AsyncIterator
from dataclasses import replace

import httpx
import pytest
from eth_account import Account
from fastapi import FastAPI
from redis.asyncio import Redis
from worker_testkit import (
    BUYER,
    CHAIN,
    MARKET,
    MODEL_NAME,
    PRICE,
    PROVIDER,
    SIGNER,
    SIGNER_KEY,
    WINDOW,
    FakeMarketplace,
    FakeSender,
    anyio_backend,
    make_worker,
    model,
    redis,
)

from agentrail_shared.compute import Challenge, Status, attestation_digest, output_hash, sign_digest
from agentrail_shared.disputes import Attestation, Disputes, form_verdict
from agentrail_shared.evm import hex_to_bytes, recover_digest, same_address, to_hex
from agentrail_verifier.app import create_challenger_app, create_verifier_app
from agentrail_verifier.challenger import Challenger, ChallengerConfig
from agentrail_verifier.store import AuditState, AuditStore
from agentrail_verifier.verifier import Verifier
from agentrail_worker.cheat import Infer, cheating, cheats_on, lazy_output
from agentrail_worker.jobs import JobState
from agentrail_worker.models import Model, load_manifest
from agentrail_worker.sandbox import SandboxError, canonical_output
from agentrail_worker.service import RefusedError, Worker

pytestmark = pytest.mark.anyio
__all__ = ["anyio_backend", "model", "redis"]  # fixtures from the kit
DATA = b"the parts arrived on time"
KEYS = [bytes([n]) * 32 for n in (0x21, 0x22, 0x23)]
ADDRS = [Account.from_key(k).address for k in KEYS]
BOT = "0x00000000000000000000000000000000000000b0"
GRIEFER = "0x00000000000000000000000000000000000000Bf"


async def honest(m: Model, data: bytes) -> bytes:
    """Stands in for the sandboxed model: deterministic and different from `lazy_output`."""
    return canonical_output(m.name, [len(data) / 1000, 0.1, 0.2, 0.3])


async def broken(_m: Model, _d: bytes) -> bytes:
    raise SandboxError("no model today")


class Net(httpx.AsyncBaseTransport):
    """Routes http://<name> to in-process apps; unknown names refuse the connection."""

    def __init__(self) -> None:
        self.apps: dict[str, FastAPI] = {}

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        app = self.apps.get(request.url.host)
        if app is None:
            raise httpx.ConnectError("down")
        return await httpx.ASGITransport(app=app).handle_async_request(request)


class World:
    def __init__(self, redis: Redis, http: httpx.AsyncClient, net: Net) -> None:
        self.redis, self.http, self.net = redis, http, net
        self.m = FakeMarketplace()
        self.m.verifiers = {a.lower() for a in ADDRS}
        self.m.balances = {BOT.lower(): 10 * PRICE, GRIEFER.lower(): 10 * PRICE}
        for i in range(3):
            self.verifier(i, honest)
        self.urls = tuple(f"http://v{i}" for i in range(3))
        self.sender = FakeSender(self.m, BOT)

    def verifier(self, i: int, infer: Infer, key: bytes | None = None) -> Verifier:
        v = Verifier(
            key=key or KEYS[i],
            chain=self.m,
            chain_id=CHAIN,
            marketplace=MARKET,
            models=load_manifest(),
            infer=infer,
        )
        self.net.apps[f"v{i}"] = create_verifier_app(v)
        return v

    def disputes(self) -> Disputes:
        return Disputes(self.m, self.http, self.urls, chain_id=CHAIN, marketplace=MARKET)

    def challenger(
        self, *, infer: Infer = honest, rate: float = 1.0, max_bond: int = PRICE, roll: float = 0.5
    ) -> Challenger:
        return Challenger(
            ChallengerConfig(MARKET, rate, max_bond),
            chain=self.m,
            sender=self.sender,
            store=AuditStore(self.redis, f"agentrail:challenger:test:{secrets.token_hex(4)}"),
            disputes=self.disputes(),
            models=load_manifest(),
            infer=infer,
            rand=lambda: roll,
        )

    async def worked_job(self, infer: Infer, *, defended: bool = True) -> tuple[int, Worker, FakeSender]:
        """A job whose receipt is on-chain, produced by a real Worker around `infer`."""
        w, sender = make_worker(
            self.redis, self.m, infer=infer, http=self.http, verifiers=self.urls if defended else ()
        )
        jid = self.m.create(DATA, model=load_manifest()[MODEL_NAME])
        await w.accept(jid, DATA)
        d = await w.queue.next("c1", block_ms=100)
        assert d is not None
        await w.handle(d)
        assert self.m.jobs[jid].status is Status.SUBMITTED
        return jid, w, sender

    def grief(self, jid: int) -> None:
        self.m.allowances[GRIEFER.lower()] = PRICE
        self.m.do_challenge(jid, GRIEFER)


@pytest.fixture
async def world(redis: Redis) -> AsyncIterator[World]:
    net = Net()
    async with httpx.AsyncClient(transport=net) as http:
        yield World(redis, http, net)


# ------------------------------------------------------------------ the cheat itself


def test_lazy_output_is_well_formed_but_not_the_model(model: Model) -> None:
    assert lazy_output(model.name, DATA) == lazy_output(model.name, DATA)
    assert lazy_output(model.name, DATA) != lazy_output(model.name, DATA + b"!")
    assert lazy_output(model.name, DATA).startswith(b'{"model":"agentrail/reference-mlp@1","scores":["0.')


async def test_cheat_rate_picks_a_stable_share(model: Model) -> None:
    inputs = [b"input %d" % i for i in range(1000)]
    assert not any(cheats_on(d, 0.0) for d in inputs)
    assert all(cheats_on(d, 1.0) for d in inputs)
    assert 200 < sum(cheats_on(d, 0.25) for d in inputs) < 300
    run = cheating(honest, 0.25)
    for d in inputs[:50]:
        want = lazy_output(model.name, d) if cheats_on(d, 0.25) else await honest(model, d)
        assert await run(model, d) == want


# ------------------------------------------------------------------ challenger


async def test_cheating_worker_is_slashed(world: World) -> None:
    jid, w, _ = await world.worked_job(cheating(honest, 1.0))
    c = world.challenger()
    await c.accept(jid, DATA)
    await c.tick()
    job = world.m.jobs[jid]
    assert job.status is Status.SLASHED
    assert world.m.credits[BUYER.lower()] == PRICE  # refunded
    assert world.m.credits[BOT.lower()] == PRICE + job.collateral // 2  # bond back + reward
    assert world.sender.sent == [("approve", PRICE), ("challenge", jid), ("resolveChallenge", jid)]
    rec = await c.store.get(jid)
    assert rec is not None
    assert rec.state is AuditState.SLASHED
    assert rec.challenge_tx is not None
    assert rec.settle_tx is not None
    assert await c.store.open_jobs() == []
    # the worker learns it and takes no more jobs
    assert await w.settle_once() == []
    wrec = await w.store.get(jid)
    assert wrec is not None
    assert wrec.state is JobState.FAILED
    assert "slashed" in (wrec.error or "")
    with pytest.raises(RefusedError, match="inactive"):
        await w.quote(BUYER, MODEL_NAME, DATA)


async def test_honest_job_is_left_alone(world: World) -> None:
    jid, _, _ = await world.worked_job(honest)
    c = world.challenger()
    await c.accept(jid, DATA)
    await c.tick()
    rec = await c.store.get(jid)
    assert rec is not None
    assert rec.state is AuditState.PASSED
    assert world.sender.sent == []


async def test_a_failed_rerun_never_challenges(world: World) -> None:
    jid, _, _ = await world.worked_job(cheating(honest, 1.0))
    c = world.challenger(infer=broken)
    await c.accept(jid, DATA)
    await c.tick()
    assert world.sender.sent == []
    assert await c.store.open_jobs() == [jid]  # retried
    world.m.now_ += WINDOW
    await c.tick()
    rec = await c.store.get(jid)
    assert rec is not None
    assert (rec.state, rec.note) == (AuditState.CLOSED, "challenge window closed")


async def test_sampling_is_secret_until_settled_and_cannot_be_rerolled(world: World) -> None:
    jid, w, _ = await world.worked_job(honest, defended=False)
    skipped, sampled = world.challenger(rate=0.1, roll=0.5), world.challenger(rate=0.1, roll=0.05)
    replies = []
    for c in (skipped, sampled):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_challenger_app(c)), base_url="http://c"
        ) as h:
            body = {"jobId": jid, "input": base64.b64encode(DATA).decode()}
            r = await h.post("/v1/audits", json=body)
            await c.tick()
            replies.append((r.status_code, r.json(), (await h.get(f"/v1/audits/{jid}")).json()))
            assert (await h.get("/v1/audits/999")).status_code == 404
            assert (await h.post("/v1/audits", json={**body, "input": "**"})).status_code == 400
            bad = {**body, "input": base64.b64encode(b"other").decode()}
            assert (await h.post("/v1/audits", json=bad)).status_code == 422
            assert (await h.post("/v1/audits", json={**body, "jobId": 999})).status_code == 404
            assert (await h.get("/health")).json() == {"ok": True}
    assert replies[0] == replies[1]  # indistinguishable while the job can still be challenged
    skipped._rand = lambda: 0.0
    await skipped.accept(jid, DATA)  # asking again does not re-roll
    assert await skipped.store.open_jobs() == []
    world.m.now_ += WINDOW
    await w.settle_once()
    views = [await c.public_view(jid) for c in (skipped, sampled)]
    assert [v and v["state"] for v in views] == ["skipped", "passed"]


async def test_a_job_that_took_over_an_id_is_audited(world: World) -> None:
    """After a reorg the id of an audited job can belong to another one: the old verdict must not cover it."""
    c = world.challenger()
    jid, _, _ = await world.worked_job(honest)
    submitted = world.m.jobs[jid]
    await c.accept(jid, DATA)
    await c.tick()
    rec = await c.store.get(jid)
    assert rec is not None
    assert rec.state is AuditState.PASSED
    await c.accept(jid, DATA)  # the same job: decided
    assert await c.store.open_jobs() == []
    world.m.jobs[jid] = replace(submitted, deadline=submitted.deadline + 1, output_hash=b"\x07" * 32)
    await c.accept(jid, DATA)
    assert await c.store.open_jobs() == [jid]
    await c.tick()
    assert world.m.jobs[jid].status is Status.SLASHED


async def test_bond_limits(world: World) -> None:
    jid, _, _ = await world.worked_job(cheating(honest, 1.0))
    capped = world.challenger(max_bond=PRICE - 1)
    await capped.accept(jid, DATA)
    await capped.tick()
    rec = await capped.store.get(jid)
    assert rec is not None
    assert rec.note == "bond over the maximum"
    poor = world.challenger()
    world.m.balances[BOT.lower()] = PRICE - 1
    await poor.accept(jid, DATA)
    await poor.tick()
    assert world.sender.sent == []
    assert await poor.store.open_jobs() == [jid]  # retried once funded
    world.m.credits[BOT.lower()] = 1  # credit at the marketplace counts
    await poor.tick()
    assert world.sender.sent[0] == ("approve", PRICE - 1)
    assert world.m.jobs[jid].status is Status.SLASHED


async def test_challenge_survives_a_restart_and_waits_for_quorum(world: World) -> None:
    jid, _, _ = await world.worked_job(cheating(honest, 1.0))
    v = {k: world.net.apps.pop(k) for k in ("v0", "v1")}  # one of three verifiers up: no quorum (M = 2)
    c = world.challenger()
    await c.accept(jid, DATA)
    await c.tick()
    assert world.m.jobs[jid].status is Status.CHALLENGED
    # crash between the challenge transaction and the record: the chain says who challenged
    await c.store.update(jid, AuditState.PENDING)
    await c.tick()
    assert world.m.jobs[jid].status is Status.CHALLENGED
    world.net.apps["v0"] = v["v0"]
    await c.tick()
    rec = await c.store.get(jid)
    assert rec is not None
    assert rec.state is AuditState.SLASHED
    assert [s[0] for s in world.sender.sent].count("challenge") == 1


async def test_no_verdict_returns_the_bond(world: World) -> None:
    jid, _, _ = await world.worked_job(cheating(honest, 1.0))
    world.net.apps.clear()
    c = world.challenger()
    await c.accept(jid, DATA)
    await c.tick()
    world.m.now_ += world.m.dispute.verdict_window + 1
    await c.tick()
    assert world.sender.sent[-1] == ("expireChallenge", jid)
    assert world.m.credits[BOT.lower()] == PRICE
    rec = await c.store.get(jid)
    assert rec is not None
    assert rec.state is AuditState.NOT_UPHELD


async def test_jobs_that_end_without_an_audit(world: World, model: Model) -> None:
    c = world.challenger()
    late = world.m.create(DATA, model=model)
    foreign = world.m.create(DATA, model=model)
    for jid in (late, foreign):
        await c.accept(jid, DATA)
    await c.tick()
    assert await c.store.open_jobs() == [late, foreign]  # no receipt yet: keep waiting
    world.m.jobs[foreign] = replace(world.m.jobs[foreign], status=Status.RECLAIMED)
    world.m.now_ += 901
    await c.tick()
    recs = [await c.store.get(j) for j in (late, foreign)]
    assert [r and r.note for r in recs] == ["no receipt in time", "job reclaimed"]
    with pytest.raises(RefusedError, match="reclaimed"):
        await c.accept(foreign, DATA)
    unknown = world.m.create(DATA, model=model)
    world.m.jobs[unknown] = replace(world.m.jobs[unknown], model_id=b"\x01" * 32)
    with pytest.raises(RefusedError, match="does not run"):
        await c.accept(unknown, DATA)


# ------------------------------------------------------------------ the worker's defence


async def test_false_challenge_is_defeated_by_the_worker(world: World) -> None:
    """The griefer tells nobody the input, but the worker kept it: it gets the verdict and its bond share."""
    jid, w, sender = await world.worked_job(honest)
    world.grief(jid)
    assert await w.settle_once() == [jid]
    assert sender.sent == [("submitReceipt", jid), ("resolveChallenge", jid)]
    assert world.m.jobs[jid].status is Status.FINALIZED
    assert world.m.credits[PROVIDER.lower()] == PRICE + PRICE // 2
    assert GRIEFER.lower() not in {k for k, v in world.m.credits.items() if v}  # bond lost
    rec = await w.store.get(jid)
    assert rec is not None
    assert rec.state is JobState.FINALIZED


async def test_input_outlives_the_verdict_window(world: World, model: Model) -> None:
    """A short job's input would expire with its deadline; a late challenge still needs it."""
    w, _ = make_worker(world.redis, world.m, infer=honest, http=world.http, verifiers=world.urls)
    jid = world.m.create(DATA, model=model, ttl=60)
    await w.accept(jid, DATA)
    key = f"{w.store.ns}:input:{jid}"
    assert await world.redis.ttl(key) <= 120
    d = await w.queue.next("c1", block_ms=100)
    assert d is not None
    await w.handle(d)
    assert await world.redis.ttl(key) > WINDOW + world.m.dispute.verdict_window


async def test_worker_does_not_relay_a_verdict_against_itself(world: World) -> None:
    jid, w, sender = await world.worked_job(cheating(honest, 1.0))
    world.grief(jid)
    assert await w.settle_once() == []
    assert world.m.jobs[jid].status is Status.CHALLENGED
    assert sender.sent == [("submitReceipt", jid)]


async def test_worker_without_verifiers_expires_an_unresolved_challenge(world: World) -> None:
    jid, w, sender = await world.worked_job(honest, defended=False)
    world.grief(jid)
    world.m.now_ += WINDOW  # due, but the verdict window is still open
    assert await w.settle_once() == []
    world.m.now_ += world.m.dispute.verdict_window
    assert await w.settle_once() == [jid]
    assert sender.sent[-1] == ("expireChallenge", jid)


# ------------------------------------------------------------------ verifier and verdicts


async def test_verifier_signs_only_challenged_jobs_with_the_right_input(world: World) -> None:
    jid, _, _ = await world.worked_job(honest)
    v = world.verifier(0, honest)
    with pytest.raises(RefusedError, match="not challenged"):
        await v.attest(jid, DATA)
    world.grief(jid)
    with pytest.raises(RefusedError, match="inputHash"):
        await v.attest(jid, b"other")
    a = await v.attest(jid, DATA)
    job = world.m.jobs[jid]
    d = attestation_digest(
        jid, job.output_hash, hex_to_bytes(a.output_hash), chain_id=CHAIN, marketplace=MARKET
    )
    assert same_address(recover_digest(d, hex_to_bytes(a.signature)) or "", ADDRS[0])
    assert hex_to_bytes(a.output_hash) == job.output_hash
    own = world.verifier(0, honest, key=SIGNER_KEY)
    with pytest.raises(RefusedError, match="own job"):
        await own.attest(jid, DATA)
    world.m.jobs[jid] = replace(job, model_id=b"\x01" * 32)
    with pytest.raises(RefusedError, match="does not run"):
        await v.attest(jid, DATA)
    world.m.jobs[jid] = job
    world.m.now_ += world.m.dispute.verdict_window + 1
    with pytest.raises(RefusedError, match="deadline"):
        await v.attest(jid, DATA)


async def test_verifier_reruns_once_and_signs_nothing_on_error(world: World) -> None:
    jid, _, _ = await world.worked_job(honest)
    world.grief(jid)
    runs = 0

    async def counted(m: Model, d: bytes) -> bytes:
        nonlocal runs
        runs += 1
        return await honest(m, d)

    v = world.verifier(0, counted)
    assert await v.attest(jid, DATA) == await v.attest(jid, DATA)
    assert runs == 1
    world.verifier(1, broken)
    body = {"jobId": jid, "input": base64.b64encode(DATA).decode()}
    assert (await world.http.post("http://v1/v1/attestations", json=body)).status_code == 503
    assert (await world.http.get("http://v0/health")).json()["verifier"] == ADDRS[0]


async def test_bad_attestations_are_dropped_before_the_transaction(world: World) -> None:
    """A lying verifier, an outsider and the provider's own key cannot swing or break the verdict."""
    jid, _, _ = await world.worked_job(honest)
    world.grief(jid)
    job = world.m.jobs[jid]
    world.verifier(0, cheating(honest, 1.0))  # one of three lies: a minority
    v = await world.disputes().collect(jid, job, DATA)
    assert v is not None
    assert v.output_hash == job.output_hash
    assert set(v.verifiers) == {ADDRS[1], ADDRS[2]}
    assert [int(a, 16) for a in v.verifiers] == sorted(int(a, 16) for a in v.verifiers)

    world.m.verifiers.discard(ADDRS[1].lower())  # signs correctly, but is no longer a verifier
    assert await world.disputes().collect(jid, job, DATA) is None

    def sign(key: bytes, who: str) -> Attestation:
        d = attestation_digest(jid, job.output_hash, job.output_hash, chain_id=CHAIN, marketplace=MARKET)
        return Attestation(
            verifier=who, output_hash=to_hex(job.output_hash), signature=to_hex(sign_digest(key, d))
        )

    d = world.disputes()
    world.m.verifiers.add(SIGNER.lower())
    assert await d._valid(sign(KEYS[2], ADDRS[2]), jid, job, SIGNER)
    assert not await d._valid(sign(KEYS[2], ADDRS[0]), jid, job, SIGNER)  # signature by another key
    assert not await d._valid(sign(SIGNER_KEY, SIGNER), jid, job, SIGNER)  # the provider's own signer


def test_form_verdict_counts_distinct_verifiers() -> None:
    a = [
        Attestation(verifier=v, output_hash=to_hex(output_hash(o)), signature="0x" + "11" * 65)
        for v, o in ((ADDRS[0], b"x"), (ADDRS[0], b"x"), (ADDRS[1], b"y"))
    ]
    assert form_verdict(a, 2) is None  # one verifier twice is one vote
    assert form_verdict(a, 1) is not None
    assert form_verdict([], 1) is None


def test_challenge_dataclass_matches_the_contract_order() -> None:
    assert list(Challenge.__annotations__) == [
        "challenger",
        "bond",
        "verdict_deadline",
        "slash_reward_bps",
        "false_challenge_reward_bps",
    ]
