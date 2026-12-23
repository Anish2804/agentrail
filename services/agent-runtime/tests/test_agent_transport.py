from __future__ import annotations

import asyncio
from typing import Any

import pytest
from agent_testkit import HOST, MERCHANT, PRICE, mandate

from agentrail_agent.approvals import QueueApprover
from agentrail_agent.budget import Status
from agentrail_agent.transport import PaymentRefusedError

pytestmark = pytest.mark.anyio

URL = f"http://{HOST}/paid"


async def test_free_resource_is_fetched_without_paying(make_rig: Any) -> None:
    rig = make_rig()
    r = await rig.transport.fetch(f"http://{HOST}/free")
    assert (r.status, r.paid, r.tx) == (200, 0, None)
    assert rig.api.paid_requests() == []
    assert rig.ledger.entries() == []


async def test_paid_resource_settles_and_is_recorded(make_rig: Any) -> None:
    rig = make_rig()
    task = rig.task()
    r = await rig.transport.fetch(URL, task=task)
    assert r.status == 200
    assert r.paid == PRICE
    assert r.tx is not None
    assert rig.api.rejections == []
    assert rig.api.settled == [
        {"slot": 0, "value": PRICE, "to": MERCHANT, "signer": rig.transport.mandate.signer}
    ]
    [entry] = rig.ledger.entries()
    assert (entry.status, entry.amount, entry.tx) == (Status.SETTLED, PRICE, r.tx)
    assert (task.spent, task.remaining) == (PRICE, 10_000 - PRICE)


async def test_each_payment_uses_the_next_free_slot(make_rig: Any) -> None:
    rig = make_rig()
    for _ in range(3):
        await rig.transport.fetch(URL)
    assert [s["slot"] for s in rig.api.settled] == [0, 1, 2]


async def test_slots_used_on_chain_are_skipped(make_rig: Any) -> None:
    rig = make_rig()
    await rig.transport.fetch(URL)
    # another process of the same agent paid with slot 1 meanwhile
    rig.chain.used.add(
        await rig.chain.x402_nonce(
            "", rig.transport.mandate.account, rig.transport.mandate.signer, rig.chain.now_s // 86_400, 1
        )
    )
    await rig.transport.fetch(URL)
    assert [s["slot"] for s in rig.api.settled] == [0, 2]


async def test_host_not_allowed_sends_nothing(make_rig: Any) -> None:
    rig = make_rig()
    for url in (
        "http://evil.test/paid",
        "file:///etc/passwd",
        f"http://user:pw@{HOST}/paid",
        "ftp://api.test/x",
    ):
        with pytest.raises(PaymentRefusedError) as e:
            await rig.transport.fetch(url)
        assert e.value.reason == "host_not_allowed"
    assert rig.api.requests == []


@pytest.mark.parametrize(
    ("over", "api_over", "reason"),
    [
        ({"max_per_payment": PRICE - 1}, {}, "over_per_payment_limit"),
        ({}, {"pay_to": "0x" + "ee" * 20}, "payee_not_allowed"),
        ({}, {"asset": "0x" + "ff" * 20}, "unsupported_scheme"),
        ({}, {"network": "eip155:1"}, "unsupported_scheme"),
        ({"expires_at": 1}, {}, "mandate_expired"),
        ({"daily_limit": PRICE - 1}, {}, "over_daily_limit"),
    ],
)
async def test_mandate_refusals_sign_nothing(
    make_rig: Any, over: dict[str, Any], api_over: dict[str, Any], reason: str
) -> None:
    rig = make_rig(mandate(**over), **api_over)
    with pytest.raises(PaymentRefusedError) as e:
        await rig.transport.fetch(URL)
    assert e.value.reason == reason
    assert rig.api.paid_requests() == []
    assert rig.ledger.entries() == []


async def test_price_cap_from_the_task_only_lowers_the_limit(make_rig: Any) -> None:
    rig = make_rig()
    with pytest.raises(PaymentRefusedError) as e:
        await rig.transport.fetch(URL, price_cap=PRICE - 1)
    assert e.value.reason == "over_requested_price_cap"
    # a cap above the mandate does not raise the mandate's limit
    rig2 = make_rig(mandate(max_per_payment=PRICE - 1))
    with pytest.raises(PaymentRefusedError) as e2:
        await rig2.transport.fetch(URL, price_cap=10**9)
    assert e2.value.reason == "over_per_payment_limit"


async def test_task_budget_and_daily_count(make_rig: Any) -> None:
    rig = make_rig(mandate(max_payments_per_day=2))
    task = rig.task(limit=10_000)
    await rig.transport.fetch(URL, task=task)
    await rig.transport.fetch(URL, task=task)
    with pytest.raises(PaymentRefusedError) as e:
        await rig.transport.fetch(URL, task=task)
    assert e.value.reason == "over_daily_payment_count"
    rig2 = make_rig()
    small = rig2.task(limit=PRICE + 1)
    await rig2.transport.fetch(URL, task=small)
    with pytest.raises(PaymentRefusedError) as e2:
        await rig2.transport.fetch(URL, task=small)
    assert e2.value.reason == "over_task_budget"


async def test_concurrent_payments_cannot_exceed_the_daily_limit(make_rig: Any) -> None:
    rig = make_rig(mandate(daily_limit=3 * PRICE))
    results = await asyncio.gather(*(rig.transport.fetch(URL) for _ in range(8)), return_exceptions=True)
    paid = [r for r in results if not isinstance(r, BaseException)]
    refused = [r for r in results if isinstance(r, PaymentRefusedError)]
    assert len(paid) == 3
    assert len(refused) == 5
    assert {r.reason for r in refused} == {"over_daily_limit"}
    assert sorted(s["slot"] for s in rig.api.settled) == [0, 1, 2]  # distinct slots under concurrency


async def test_approval_granted_pays_and_denied_releases(make_rig: Any) -> None:
    approver = QueueApprover(timeout_s=5)
    rig = make_rig(mandate(approval_above=PRICE - 1), approver=approver)
    pending = asyncio.create_task(rig.transport.fetch(URL))
    while not approver.pending():
        await asyncio.sleep(0)
    [p] = approver.pending()
    assert (p.intent.amount, p.intent.pay_to) == (PRICE, MERCHANT)
    assert approver.resolve(p.id, True)
    assert (await pending).paid == PRICE

    denied = asyncio.create_task(rig.transport.fetch(URL))
    while not approver.pending():
        await asyncio.sleep(0)
    approver.resolve(approver.pending()[0].id, False)
    with pytest.raises(PaymentRefusedError) as e:
        await denied
    assert e.value.reason == "approval_denied"
    assert len(rig.api.paid_requests()) == 1
    assert [x.status for x in rig.ledger.entries()] == [Status.SETTLED]


async def test_unanswered_approval_is_a_no(make_rig: Any) -> None:
    rig = make_rig(mandate(approval_above=0), approver=QueueApprover(timeout_s=0.01))
    with pytest.raises(PaymentRefusedError) as e:
        await rig.transport.fetch(URL)
    assert e.value.reason == "approval_denied"
    assert rig.api.paid_requests() == []


async def test_server_refusal_releases_the_reservation(make_rig: Any) -> None:
    rig = make_rig(mode="refuse")
    task = rig.task()
    with pytest.raises(PaymentRefusedError) as e:
        await rig.transport.fetch(URL, task=task)
    assert (e.value.reason, e.value.detail) == ("server_refused_payment", "refused_by_facilitator")
    assert rig.ledger.entries() == []
    assert task.remaining == task.limit


@pytest.mark.parametrize("mode", ["error500", "drop"])
async def test_unobservable_outcome_stays_counted(make_rig: Any, mode: str) -> None:
    rig = make_rig(mode=mode)
    task = rig.task()
    with pytest.raises(PaymentRefusedError) as e:
        await rig.transport.fetch(URL, task=task)
    assert e.value.reason == "payment_outcome_unknown"
    [entry] = rig.ledger.entries()
    assert entry.status is Status.UNKNOWN
    assert rig.ledger.window(rig.chain.now_s) == (PRICE, 1)
    assert task.spent == PRICE


@pytest.mark.parametrize("reason", ["settlement_pending", "unexpected_settle_error"])
async def test_a_402_whose_settlement_may_still_land_stays_counted(make_rig: Any, reason: str) -> None:
    rig = make_rig(mode="refuse", error=reason)
    task = rig.task()
    with pytest.raises(PaymentRefusedError, match="payment_outcome_unknown"):
        await rig.transport.fetch(URL, task=task)
    [e] = rig.ledger.entries()
    assert (e.status, task.spent) == (Status.UNKNOWN, PRICE)
    assert e.nonce is not None
    rig.chain.used.add(bytes.fromhex(e.nonce[2:]))  # it did land
    assert (await rig.transport.reconcile())["settled"] == 1


async def test_no_free_slot_refuses_and_releases(make_rig: Any) -> None:
    rig = make_rig(mandate(max_payments_per_day=2))
    m = rig.transport.mandate
    for slot in range(2):
        rig.chain.used.add(
            await rig.chain.x402_nonce("", m.account, m.signer, rig.chain.now_s // 86_400, slot)
        )
    with pytest.raises(PaymentRefusedError) as e:
        await rig.transport.fetch(URL)
    assert e.value.reason == "no_free_slot"
    assert rig.ledger.entries() == []


async def test_telemetry_never_records_signatures(make_rig: Any) -> None:
    rig = make_rig()
    await rig.transport.fetch(URL)
    sig = rig.api.paid_requests()[0].headers["PAYMENT-SIGNATURE"]
    text = repr(rig.transport.telemetry.events)
    assert sig not in text
    assert "signature" not in text.lower()
    assert rig.transport.telemetry.paid.get() == PRICE


async def test_signer_must_match_mandate(make_rig: Any) -> None:
    with pytest.raises(ValueError, match="signer"):
        make_rig(mandate(signer="0x" + "12" * 20))
