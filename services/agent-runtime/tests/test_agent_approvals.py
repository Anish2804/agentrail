"""RedisApprover (ADR-041): payments above approval_above wait for an operator decision in Redis (DB 12)."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Callable

import pytest
from agent_testkit import HOST, MERCHANT, PRICE, Rig, mandate
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from agentrail_agent.approvals import RedisApprover
from agentrail_agent.transport import PaymentRefusedError
from agentrail_api.approvals import ApprovalRequest, ApprovalStore, DecisionIn, approval_digest

pytestmark = pytest.mark.anyio
REDIS_TEST_URL = os.environ.get("REDIS_URL", "redis://127.0.0.1:16380/0").rsplit("/", 1)[0] + "/12"
URL = f"http://{HOST}/paid"


@pytest.fixture
async def store() -> AsyncIterator[ApprovalStore]:
    r = Redis.from_url(REDIS_TEST_URL)
    try:
        await r.flushdb()
    except (OSError, ConnectionError, RedisConnectionError) as e:
        if os.environ.get("AGENTRAIL_REQUIRE_SERVICES") == "1":
            raise
        pytest.skip(f"Redis not available ({type(e).__name__})")
    yield ApprovalStore(r)
    await r.aclose()


async def next_request(store: ApprovalStore) -> ApprovalRequest:
    for _ in range(200):
        pending = await store.pending()
        if pending:
            return pending[0]
        await asyncio.sleep(0.01)
    raise AssertionError("no approval request appeared")


def rig_with(make_rig: Callable[..., Rig], store: ApprovalStore, timeout_s: float = 5.0) -> Rig:
    m = mandate(approval_above=0)
    return make_rig(m, approver=RedisApprover(store, m, timeout_s))


async def test_operator_approval_pays_exactly_the_requested_payment(
    make_rig: Callable[..., Rig], store: ApprovalStore
) -> None:
    rig = rig_with(make_rig, store)
    pay = asyncio.create_task(rig.transport.fetch(URL))
    req = await next_request(store)
    assert (req.url, req.pay_to, req.amount, req.account) == (
        URL,
        MERCHANT,
        str(PRICE),
        rig.transport.mandate.account,
    )
    assert rig.api.paid_requests() == []  # nothing signed while waiting
    assert (
        await store.resolve(req.id, DecisionIn(approved=True, intent_hash=req.intent_hash), "operator")
        == "ok"
    )
    assert (await pay).paid == PRICE
    assert await store.pending() == []


async def test_operator_denial_releases_the_reservation(
    make_rig: Callable[..., Rig], store: ApprovalStore
) -> None:
    rig = rig_with(make_rig, store)
    pay = asyncio.create_task(rig.transport.fetch(URL))
    req = await next_request(store)
    await store.resolve(req.id, DecisionIn(approved=False, intent_hash=req.intent_hash), "operator")
    with pytest.raises(PaymentRefusedError, match="approval_denied"):
        await pay
    assert rig.ledger.entries() == []
    assert rig.api.settled == []


async def test_no_answer_is_no_and_a_late_approval_cannot_pay(
    make_rig: Callable[..., Rig], store: ApprovalStore
) -> None:
    # 2 s, not 1: expires_at is whole seconds (now + int(timeout)) and pending() lists only requests with
    # expires_at >= now + 1, so a 1 s request is visible only within the second it was made (flaky on slow CI)
    rig = rig_with(make_rig, store, timeout_s=2.0)
    pay = asyncio.create_task(rig.transport.fetch(URL))
    req = await next_request(store)
    with pytest.raises(PaymentRefusedError, match="approval_denied"):
        await pay
    late = await store.resolve(req.id, DecisionIn(approved=True, intent_hash=req.intent_hash), "operator")
    assert late == "already_resolved"
    assert rig.api.settled == []


async def test_a_decision_for_another_payment_is_not_applied(
    make_rig: Callable[..., Rig], store: ApprovalStore
) -> None:
    rig = rig_with(make_rig, store)
    pay = asyncio.create_task(rig.transport.fetch(URL))
    req = await next_request(store)
    # a forged decision written straight into Redis (bypassing the API's intent check) names another payment
    forged = '{"approved": true, "intentHash": "0x' + "00" * 32 + '", "by": "x", "at": 0}'
    await store._r.rpush(store._decision(req.id), forged)
    with pytest.raises(PaymentRefusedError, match="approval_denied"):
        await pay
    assert rig.api.settled == []


# ------------------------------------------------------------------ owner-signed approvals (ADR-042)

OWNER_SIG = "0x" + "ab" * 20 + "cd" * 200


class OwnerCheck:
    """Accepts exactly OWNER_SIG for the digest of the request it is asked about (records the digest)."""

    def __init__(self) -> None:
        self.digests: list[bytes] = []

    async def __call__(self, account: str, digest: bytes, signature: bytes) -> bool:
        self.digests.append(digest)
        return signature == bytes.fromhex(OWNER_SIG[2:])


def owner_rig(make_rig: Callable[..., Rig], store: ApprovalStore, check: OwnerCheck) -> Rig:
    m = mandate(approval_above=0, approval_by="owner")
    return make_rig(m, approver=RedisApprover(store, m, 5.0, check))


async def test_owner_signed_approval_pays(make_rig: Callable[..., Rig], store: ApprovalStore) -> None:
    check = OwnerCheck()
    rig = owner_rig(make_rig, store, check)
    pay = asyncio.create_task(rig.transport.fetch(URL))
    req = await next_request(store)
    assert req.approval_by == "owner"
    ok = DecisionIn(approved=True, intent_hash=req.intent_hash, signature=OWNER_SIG)
    assert await store.resolve(req.id, ok, "owner") == "ok"
    assert (await pay).paid == PRICE
    m = rig.transport.mandate
    assert check.digests == [approval_digest(req.intent_hash, m.chain_id, m.account)]


@pytest.mark.parametrize("signature", [None, "0x" + "11" * 100])
async def test_owner_mode_refuses_an_operator_or_forged_approval(
    make_rig: Callable[..., Rig], store: ApprovalStore, signature: str | None
) -> None:
    rig = owner_rig(make_rig, store, OwnerCheck())
    pay = asyncio.create_task(rig.transport.fetch(URL))
    req = await next_request(store)
    # written straight into the store, as a holder of Redis access could (the API would refuse it)
    await store.resolve(
        req.id, DecisionIn(approved=True, intent_hash=req.intent_hash, signature=signature), "x"
    )
    with pytest.raises(PaymentRefusedError, match="approval_denied"):
        await pay
    assert rig.api.settled == []


async def test_owner_mode_denies_when_the_check_fails(
    make_rig: Callable[..., Rig], store: ApprovalStore
) -> None:
    async def down(account: str, digest: bytes, signature: bytes) -> bool:
        raise ConnectionError("node down")

    m = mandate(approval_above=0, approval_by="owner")
    rig = make_rig(m, approver=RedisApprover(store, m, 5.0, down))
    pay = asyncio.create_task(rig.transport.fetch(URL))
    req = await next_request(store)
    await store.resolve(
        req.id, DecisionIn(approved=True, intent_hash=req.intent_hash, signature=OWNER_SIG), "o"
    )
    with pytest.raises(PaymentRefusedError, match="approval_denied"):
        await pay
    assert rig.api.settled == []


def test_owner_mode_needs_a_verifier() -> None:
    store = ApprovalStore(Redis.from_url(REDIS_TEST_URL))  # never connects
    with pytest.raises(ValueError, match="verifier"):
        RedisApprover(store, mandate(approval_above=0, approval_by="owner"))
