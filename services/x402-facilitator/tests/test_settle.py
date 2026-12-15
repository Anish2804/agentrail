"""Settlement on real Postgres + Redis with a scripted chain: exactly-once, idempotency, conflicts, failure
paths and the reconciler."""

from __future__ import annotations

import asyncio

import pytest

from agentrail_facilitator.reconciler import MAX_ATTEMPTS, Reconciler
from agentrail_facilitator.schemes import exact
from agentrail_facilitator.sender import BroadcastUncertainError, SendRejectedError
from agentrail_shared.x402 import errors

from .conftest import NOW, World, eip3009_request, new_payer

pytestmark = pytest.mark.anyio


def fund(w: World, *payers: str) -> None:
    for a in payers:
        w.chain.balances[a.lower()] = 10**12


def mark_used_on_mine(w: World, payer: str, nonce: str) -> None:
    w.sender.on_mine = lambda: w.chain.used.add((payer.lower(), nonce))


async def test_settles_once_and_repeats_idempotently(world: World) -> None:
    p = new_payer()
    fund(world, p.address)
    req = eip3009_request(p)
    mark_used_on_mine(world, p.address, req.payment_payload.payload["authorization"]["nonce"])
    first = await world.f.settle(req)
    assert first.success, first.error_reason
    assert first.transaction == world.sender.sent[0][1].hash
    assert first.amount == "10000"
    again = await world.f.settle(req)  # chain now says "nonce used": the store answers, no new tx
    assert again == first
    assert len(world.sender.sent) == 1
    ident = exact.identify(world.f.settings, req)
    assert ident is not None
    row = await world.store.get(ident.payment_id)
    assert row is not None
    assert (row.status, row.block_number, row.tx_hash) == ("settled", 101, first.transaction)
    # /verify after settlement: the payment is spent
    assert (await world.f.verify(req)).invalid_reason == errors.NONCE_USED


async def test_concurrent_settles_send_exactly_one_transaction(world: World) -> None:
    """The race gate: 25 simultaneous /settle calls for one payment -> one tx, 25 identical successes."""
    p = new_payer()
    fund(world, p.address)
    req = eip3009_request(p)
    results = await asyncio.gather(*(world.f.settle(req) for _ in range(25)))
    assert len(world.sender.sent) == 1
    assert {r.success for r in results} == {True}
    assert {r.transaction for r in results} == {world.sender.sent[0][1].hash}
    assert (
        world.f.metrics.duplicates.get({"status": "settling"})
        + world.f.metrics.duplicates.get({"status": "submitted"})
        + world.f.metrics.duplicates.get({"status": "settled"})
        == 24
    )


async def test_late_duplicate_after_settlement_gets_the_same_answer(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A duplicate whose first lookup ran before the winner's claim, and whose verification ran after the
    winner's transaction was mined (nonce used), must get the winner's result (e2e /settle race)."""
    p = new_payer()
    fund(world, p.address)
    req = eip3009_request(p)
    mark_used_on_mine(world, p.address, req.payment_payload.payload["authorization"]["nonce"])
    first = await world.f.settle(req)
    assert first.success
    real_get = world.store.get
    calls = 0

    async def stale_first_get(payment_id: str) -> object:
        nonlocal calls
        calls += 1
        return None if calls == 1 else await real_get(payment_id)

    monkeypatch.setattr(world.store, "get", stale_first_get)
    late = await world.f.settle(req)
    assert late == first
    assert len(world.sender.sent) == 1


async def test_many_payments_concurrently_each_settle_once(world: World) -> None:
    payers = [new_payer() for _ in range(10)]
    fund(world, *(p.address for p in payers))
    reqs = [eip3009_request(p) for p in payers]
    results = await asyncio.gather(*(world.f.settle(r) for r in reqs for _ in range(3)))
    assert all(r.success for r in results)
    assert len(world.sender.sent) == 10
    assert (await world.store.counts()) == {"settled": 10}


async def test_different_payload_same_nonce_conflicts(world: World) -> None:
    p = new_payer()
    fund(world, p.address)
    nonce = b"\x07" * 32
    assert (await world.f.settle(eip3009_request(p, nonce=nonce))).success
    other = await world.f.settle(eip3009_request(p, nonce=nonce, valid_before=NOW + 40))
    assert (other.success, other.error_reason) == (False, errors.PAYLOAD_CONFLICT)


async def test_invalid_payment_is_not_stored(world: World) -> None:
    p = new_payer()  # unfunded
    r = await world.f.settle(eip3009_request(p))
    assert (r.success, r.error_reason, r.transaction) == (False, errors.INSUFFICIENT_FUNDS, "")
    assert await world.store.counts() == {}
    assert world.sender.sent == []


async def test_revert_marks_failed_unless_settled_elsewhere(world: World) -> None:
    p = new_payer()
    fund(world, p.address)
    world.sender.outcomes = ["revert"]
    r = await world.f.settle(eip3009_request(p))
    assert (r.success, r.error_reason) == (False, errors.INVALID_TX_STATE)
    assert r.transaction == world.sender.sent[0][1].hash

    # front-run: our tx reverts because the payer's authorization was already used by someone else
    q = new_payer()
    fund(world, q.address)
    req = eip3009_request(q)
    nonce = req.payment_payload.payload["authorization"]["nonce"]

    def front_run() -> None:
        world.chain.used.add((q.address.lower(), nonce))
        world.chain.used_logs[(q.address.lower(), nonce)] = "0x" + "cc" * 32

    world.sender.outcomes = ["revert"]
    world.sender.after_send = front_run
    r = await world.f.settle(req)
    assert (r.success, r.transaction) == (True, "0x" + "cc" * 32)


async def test_send_rejected_fails_without_broadcast(world: World) -> None:
    p = new_payer()
    fund(world, p.address)
    world.sender.outcomes = [SendRejectedError("would revert: nope")]
    r = await world.f.settle(eip3009_request(p))
    assert (r.success, r.error_reason, r.transaction) == (False, errors.INVALID_TX_STATE, "")
    assert (await world.store.counts()) == {"failed": 1}


async def test_pending_then_reconciled(world: World) -> None:
    """No receipt within the timeout: settlement_pending with the tx hash; the reconciler finishes it."""
    p = new_payer()
    fund(world, p.address)
    world.f.settings.receipt_timeout_s = 0.6
    world.f.settings.stuck_after_s = 0.0
    world.sender.outcomes = ["pending"]
    r = await world.f.settle(eip3009_request(p))
    tx = world.sender.sent[0][1].hash
    assert (r.success, r.error_reason, r.transaction) == (False, errors.SETTLEMENT_PENDING, tx)
    world.node.mine(tx)
    assert await Reconciler(world.f, world.redis).tick() == 1
    assert (await world.store.counts()) == {"settled": 1}


async def test_broadcast_uncertain_returns_pending_with_known_hash(world: World) -> None:
    p = new_payer()
    fund(world, p.address)
    world.sender.outcomes = [BroadcastUncertainError("timeout")]
    r = await world.f.settle(eip3009_request(p))
    assert (r.success, r.error_reason) == (False, errors.SETTLEMENT_PENDING)
    assert r.transaction == world.sender.sent[0][1].hash


async def test_reconciler_replaces_stuck_rebroadcasts_dropped_and_expires(world: World) -> None:
    world.f.settings.receipt_timeout_s = 0.3
    world.f.settings.stuck_after_s = 0.0
    rec = Reconciler(world.f, world.redis)

    # stuck (node knows the tx): replaced with bumped fees, same tx nonce; then mined
    a = new_payer()
    fund(world, a.address)
    world.sender.outcomes = ["pending", "mine"]
    await world.f.settle(eip3009_request(a))
    await rec.tick()
    kinds = [k for k, _ in world.sender.sent]
    assert kinds == ["send", "replace"]
    assert world.sender.sent[1][1].nonce == world.sender.sent[0][1].nonce
    assert world.sender.sent[1][1].max_fee_per_gas > world.sender.sent[0][1].max_fee_per_gas
    await rec.tick()
    assert (await world.store.counts()) == {"settled": 1}

    # dropped (node forgot it): rebroadcast as a new send
    b = new_payer()
    fund(world, b.address)
    world.sender.outcomes = ["drop", "mine"]
    await world.f.settle(eip3009_request(b))
    await rec.tick()
    assert [k for k, _ in world.sender.sent][-2:] == ["send", "send"]

    # expired before anything was mined: failed
    c = new_payer()
    fund(world, c.address)
    world.sender.outcomes = ["pending"]
    await world.f.settle(eip3009_request(c))
    world.chain.ts = NOW + 100
    await rec.tick()
    counts = await world.store.counts()
    assert counts.get("failed") == 1


async def test_reconciler_gives_up_after_max_attempts(world: World) -> None:
    world.f.settings.receipt_timeout_s = 0.2
    world.f.settings.stuck_after_s = 0.0
    p = new_payer()
    fund(world, p.address)
    world.sender.outcomes = ["pending"] * (MAX_ATTEMPTS + 2)
    await world.f.settle(eip3009_request(p))
    rec = Reconciler(world.f, world.redis)
    for _ in range(MAX_ATTEMPTS + 1):
        await rec.tick()
    row_counts = await world.store.counts()
    assert row_counts == {"failed": 1}
    assert len(world.sender.sent) == MAX_ATTEMPTS


async def test_reconciler_settling_row_after_crash(world: World) -> None:
    """A row left in `settling` (process died between claim and broadcast) is broadcast by the reconciler."""
    world.f.settings.stuck_after_s = 0.0
    p = new_payer()
    fund(world, p.address)
    req = eip3009_request(p)
    verdict = await exact.verify(world.f.settings, world.chain, req)
    assert verdict.plan is not None
    _, created = await world.store.claim(verdict.plan, world.f.settings.network)
    assert created
    await Reconciler(world.f, world.redis).tick()
    await Reconciler(world.f, world.redis).tick()
    row = await world.store.get(verdict.plan.payment_id)
    assert row is not None
    assert row.status == "settled"
    assert row.tx_hashes == (world.sender.sent[0][1].hash,)


async def test_reconciler_runs_one_instance_at_a_time(world: World) -> None:
    lock = world.redis.lock("agentrail:facilitator:reconciler", timeout=5)
    assert await lock.acquire()
    try:
        assert await Reconciler(world.f, world.redis).tick() == 0
    finally:
        await lock.release()


async def test_supported_and_verify_extra(world: World) -> None:
    sup = world.f.supported().wire()
    assert sup["kinds"][0]["network"] == "eip155:31337"
    assert sup["kinds"][0]["extra"]["assetTransferMethods"] == ["eip3009", "permit2"]
    assert sup["signers"] == {"eip155:*": [world.sender.address]}
    p = new_payer()
    fund(world, p.address)
    v = await world.f.verify(eip3009_request(p))
    assert v.is_valid
    assert v.extra is not None
    assert v.extra["paymentId"].startswith("0x")


async def test_reconciler_ignores_other_networks(world: World) -> None:
    """Facilitators of different chains may share Postgres and Redis: a stuck row of another network is never
    reconciled against this facilitator's chain (it would be judged by the wrong chain's state and clock)."""
    world.f.settings.stuck_after_s = 0.0
    p = new_payer()
    fund(world, p.address)
    req = eip3009_request(p)
    verdict = await exact.verify(world.f.settings, world.chain, req)
    assert verdict.plan is not None
    _, created = await world.store.claim(verdict.plan, "eip155:84532")  # another facilitator's row
    assert created
    world.chain.ts = NOW + 10_000  # this chain says "expired"
    assert await Reconciler(world.f, world.redis).tick() == 0
    row = await world.store.get(verdict.plan.payment_id)
    assert row is not None
    assert row.status == "settling"
    assert world.sender.sent == []
    assert await world.store.counts(world.f.settings.network) == {}
    assert await world.store.counts("eip155:84532") == {"settling": 1}
