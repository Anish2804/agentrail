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
from agentrail_api.approvals import ApprovalRequest, ApprovalStore, DecisionIn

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
    rig = rig_with(make_rig, store, timeout_s=1.0)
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
