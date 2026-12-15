"""Phase 5b (ADR-040): risk agent, reconciliation, POST transport, agent profiles, delegation, selling agents.

The agent-to-agent tests run the buyer's real transport against the real seller app (paywall middleware +
Redis replay lock) in process; the seller's facilitator verifies payments the way the chain would
(agent_testkit.verify_payment), and the seller's own job pays a merchant through its own transport.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import httpx
import pytest
from agent_testkit import (
    ACCOUNT,
    ASSET,
    CHAIN_ID,
    HOST,
    MERCHANT,
    NOW,
    PRICE,
    FakeChain,
    Rig,
    build_rig,
    mandate,
    verify_payment,
)
from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from agentrail_agent.agents import ORCHESTRATOR, RESEARCH, Peer, check_peers
from agentrail_agent.budget import Entry, Status
from agentrail_agent.loop import RunResult, run_task
from agentrail_agent.model import ScriptedModel, Step
from agentrail_agent.risk import RiskLimits, RiskReason, assess
from agentrail_agent.seller import SellerConfig, create_seller_app
from agentrail_agent.tools import Toolbox
from agentrail_agent.transport import PaymentRefusedError
from agentrail_api.x402 import FacilitatorClient, PaywallConfig
from agentrail_shared.evm import checksum
from agentrail_shared.x402.models import FacilitatorRequest, SettleResponse, VerifyResponse

pytestmark = pytest.mark.anyio

SELLER = checksum("0x" + "5e" * 20)
SELLER_HOST = "seller.test"
SELLER_PRICE = 3_000
REDIS_TEST_URL = os.environ.get("REDIS_URL", "redis://127.0.0.1:16380/0").rsplit("/", 1)[0] + "/14"


# ------------------------------------------------------------------------------------------- risk agent


def entry(
    amount: int, *, at: int = NOW - 3_600, status: Status = Status.SETTLED, to: str = MERCHANT
) -> Entry:
    return Entry(f"e{amount}{at}{status}", at, amount, status, pay_to=to)


def test_risk_allows_normal_payments_with_the_defaults() -> None:
    history = [entry(1_000), entry(1_100), entry(900)]
    assert assess(RiskLimits(), pay_to=MERCHANT, amount=1_200, now=NOW, history=history) is None


def test_risk_velocity() -> None:
    limits = RiskLimits(max_payments_per_minute=3)
    recent = [entry(1, at=NOW - 10), entry(1, at=NOW - 20), entry(1, at=NOW - 59)]
    assert assess(limits, pay_to=MERCHANT, amount=1, now=NOW, history=recent) is RiskReason.VELOCITY
    older = [*recent[:2], entry(1, at=NOW - 60)]  # a minute ago exactly: out of the window
    assert assess(limits, pay_to=MERCHANT, amount=1, now=NOW, history=older) is None


def test_risk_new_payee_cap_applies_until_a_payment_settled() -> None:
    limits = RiskLimits(new_payee_max=500)
    assert assess(limits, pay_to=MERCHANT, amount=501, now=NOW, history=[]) is RiskReason.NEW_PAYEE
    assert assess(limits, pay_to=MERCHANT, amount=500, now=NOW, history=[]) is None
    unknown_only = [entry(400, status=Status.UNKNOWN)]
    assert assess(limits, pay_to=MERCHANT, amount=501, now=NOW, history=unknown_only) is RiskReason.NEW_PAYEE
    known = [entry(400, to=MERCHANT.lower())]  # same address, other spelling
    assert assess(limits, pay_to=MERCHANT, amount=501, now=NOW, history=known) is None


def test_risk_price_jump_against_the_payees_own_median() -> None:
    limits = RiskLimits(price_jump_factor=5)
    history = [entry(1_000), entry(1_000), entry(1_200)]
    assert assess(limits, pay_to=MERCHANT, amount=5_000, now=NOW, history=history) is None
    assert assess(limits, pay_to=MERCHANT, amount=5_001, now=NOW, history=history) is RiskReason.PRICE_JUMP
    assert (
        assess(limits, pay_to=MERCHANT, amount=5_001, now=NOW, history=history[:2]) is None
    )  # too little history
    other = [entry(1_000, to=SELLER)] * 3
    assert assess(limits, pay_to=MERCHANT, amount=50_000, now=NOW, history=other) is None


def test_risk_unreconciled_payments_stop_spending() -> None:
    limits = RiskLimits(max_unknown=2)
    history = [entry(1, status=Status.UNKNOWN), entry(2, status=Status.UNKNOWN)]
    assert assess(limits, pay_to=MERCHANT, amount=1, now=NOW, history=history) is RiskReason.UNKNOWN_OUTCOMES


def test_risk_rules_can_be_turned_off() -> None:
    off = RiskLimits(
        max_payments_per_minute=None, new_payee_max=None, price_jump_factor=None, max_unknown=None
    )
    history = [entry(1, at=NOW, status=Status.UNKNOWN)] * 50
    assert assess(off, pay_to=MERCHANT, amount=10**9, now=NOW, history=history) is None
    with pytest.raises(ValidationError):
        RiskLimits(price_jump_factor=1)


async def test_risk_refusal_happens_before_reserving_or_signing(make_rig: Callable[..., Rig]) -> None:
    rig = make_rig(mandate(risk={"max_payments_per_minute": 2}))
    for _ in range(2):
        assert (await rig.transport.fetch(f"http://{HOST}/paid")).paid == PRICE
    with pytest.raises(PaymentRefusedError) as e:
        await rig.transport.fetch(f"http://{HOST}/paid")
    assert e.value.reason == RiskReason.VELOCITY.value
    assert rig.ledger.window(NOW) == (2 * PRICE, 2)
    assert len(rig.api.paid_requests()) == 2  # nothing signed for the refused one
    rig.chain.now_s += 60
    assert (await rig.transport.fetch(f"http://{HOST}/paid")).paid == PRICE


async def test_mandate_without_risk_section_gets_the_defaults(make_rig: Callable[..., Rig]) -> None:
    assert mandate().risk == RiskLimits()


# ------------------------------------------------------------------------------------------- reconcile


async def _unknown_payment(rig: Rig) -> Entry:
    rig.api.mode = "error500"
    with pytest.raises(PaymentRefusedError, match="payment_outcome_unknown"):
        await rig.transport.fetch(f"http://{HOST}/paid")
    rig.api.mode = "settle"
    (e,) = rig.ledger.entries()
    assert e.status is Status.UNKNOWN
    assert e.nonce is not None
    assert e.valid_before is not None
    return e


def nonce_of(e: Entry) -> bytes:
    assert e.nonce is not None
    return bytes.fromhex(e.nonce[2:])


def expiry_of(e: Entry) -> int:
    assert e.valid_before is not None
    return e.valid_before


async def test_reconcile_settles_a_payment_that_landed(make_rig: Callable[..., Rig]) -> None:
    rig = make_rig()
    e = await _unknown_payment(rig)
    rig.chain.used.add(nonce_of(e))
    assert await rig.transport.reconcile() == {"settled": 1, "released": 0, "still_unknown": 0}
    assert rig.ledger.entries()[0].status is Status.SETTLED
    assert rig.ledger.window(NOW) == (PRICE, 1)


async def test_reconcile_releases_an_expired_unused_authorization(make_rig: Callable[..., Rig]) -> None:
    rig = make_rig()
    e = await _unknown_payment(rig)
    assert await rig.transport.reconcile() == {"settled": 0, "released": 0, "still_unknown": 1}
    rig.chain.now_s = expiry_of(e) + 1
    assert await rig.transport.reconcile() == {"settled": 0, "released": 1, "still_unknown": 0}
    assert rig.ledger.entries() == []


async def test_slot_of_a_pending_unknown_payment_is_not_reused(make_rig: Callable[..., Rig]) -> None:
    rig = make_rig()
    await _unknown_payment(rig)
    await rig.transport.fetch(f"http://{HOST}/paid")
    assert [s["slot"] for s in rig.api.settled] == [1]  # slot 0 may still settle: never signed twice


async def test_too_many_unknown_outcomes_stop_payments_until_reconciled(make_rig: Callable[..., Rig]) -> None:
    rig = make_rig(mandate(risk={"max_unknown": 1}))
    e = await _unknown_payment(rig)
    with pytest.raises(PaymentRefusedError, match=RiskReason.UNKNOWN_OUTCOMES.value):
        await rig.transport.fetch(f"http://{HOST}/paid")
    rig.chain.used.add(nonce_of(e))
    await rig.transport.reconcile()
    assert (await rig.transport.fetch(f"http://{HOST}/paid")).paid == PRICE


# ------------------------------------------------------------------------------------------- POST transport


async def test_post_body_is_sent_again_with_the_payment(make_rig: Callable[..., Rig]) -> None:
    rig = make_rig()
    r = await rig.transport.fetch(f"http://{HOST}/paid-task", method="POST", json_body={"task": "hello"})
    assert r.paid == PRICE
    first, paid = rig.api.requests
    assert first.method == paid.method == "POST"
    assert json.loads(first.content) == json.loads(paid.content) == {"task": "hello"}
    assert paid.headers["content-type"] == "application/json"
    with pytest.raises(ValueError, match="unsupported method"):
        await rig.transport.fetch(f"http://{HOST}/paid", method="DELETE")


# ------------------------------------------------------------------------------------------- profiles, peers


def research_peer(url: str = f"http://{HOST}/paid-research") -> Peer:
    return Peer(name="research", url=url, description="Finds facts on allowed hosts")


def test_peer_config_is_validated() -> None:
    for bad in ("Research", "1x", "a" * 33, "re search"):
        with pytest.raises(ValidationError):
            Peer(name=bad, url="http://x.test/t", description="d")
    for bad_url in ("ftp://x.test/t", "http://u:p@x.test/t", "x.test/t"):
        with pytest.raises(ValidationError):
            Peer(name="ok", url=bad_url, description="d")
    m = mandate()
    check_peers((research_peer(),), m)
    with pytest.raises(ValueError, match="not in the mandate"):
        check_peers((research_peer("http://evil.test/t"),), m)
    with pytest.raises(ValueError, match="duplicate"):
        check_peers((research_peer(), research_peer()), m)


async def test_profiles_expose_and_run_only_their_tools(make_rig: Callable[..., Rig]) -> None:
    rig = make_rig()
    research = Toolbox(rig.transport, rig.task())
    assert [d["name"] for d in research.definitions] == ["fetch_resource", "budget_status"]
    out = await research.run("delegate_task", {"agent": "research", "task": "x", "max_price": None})
    assert json.loads(out.content)["error"] == "unknown_tool"
    orch = Toolbox(rig.transport, rig.task(), profile=ORCHESTRATOR, peers=(research_peer(),))
    assert [d["name"] for d in orch.definitions] == ["delegate_task", "budget_status"]
    assert orch.definitions[0]["input_schema"]["properties"]["agent"]["enum"] == ["research"]
    out = await orch.run("fetch_resource", {"url": f"http://{HOST}/paid", "max_price": None})
    assert json.loads(out.content)["error"] == "unknown_tool"
    assert rig.api.requests == []
    with pytest.raises(ValueError, match="needs at least one peer"):
        Toolbox(rig.transport, rig.task(), profile=ORCHESTRATOR)


async def test_orchestrator_hires_a_peer_by_name(make_rig: Callable[..., Rig]) -> None:
    rig = make_rig(body='{"answer": "block 42"}')
    orch = Toolbox(rig.transport, rig.task(), profile=ORCHESTRATOR, peers=(research_peer(),))
    out = await orch.run("delegate_task", {"agent": "research", "task": "latest block?", "max_price": 2_000})
    result = json.loads(out.content)
    assert (result["paid"], result["status"]) == (PRICE, 200)
    assert json.loads(result["untrusted_content"]) == {"answer": "block 42"}
    assert "untrusted" in result["note"]
    paid = rig.api.paid_requests()[0]
    assert (paid.method, str(paid.url)) == ("POST", f"http://{HOST}/paid-research")
    assert json.loads(paid.content) == {"task": "latest block?"}


async def test_delegate_refuses_unknown_agents_and_over_price(make_rig: Callable[..., Rig]) -> None:
    rig = make_rig()
    orch = Toolbox(rig.transport, rig.task(), profile=ORCHESTRATOR, peers=(research_peer(),))
    out = await orch.run("delegate_task", {"agent": "evil", "task": "x", "max_price": None})
    assert json.loads(out.content)["error"] == "unknown_agent"
    out = await orch.run("delegate_task", {"agent": "research", "task": "x", "max_price": PRICE - 1})
    assert json.loads(out.content)["reason"] == "over_requested_price_cap"
    out = await orch.run("delegate_task", {"agent": "research", "task": "x" * 2_001, "max_price": None})
    assert json.loads(out.content)["error"] == "invalid_input"
    assert rig.api.settled == []


async def test_orchestrator_loop_uses_its_profile(make_rig: Callable[..., Rig]) -> None:
    rig = make_rig()
    seen: list[tuple[str, list[str]]] = []

    class Spy(ScriptedModel):
        async def respond(self, *, system: str, messages: Any, tools: Any) -> Any:
            seen.append((system, [t["name"] for t in tools]))
            return await super().respond(system=system, messages=messages, tools=tools)

    model = Spy(
        [
            Step(tool_calls=[("delegate_task", {"agent": "research", "task": "t", "max_price": None})]),
            Step(text="combined"),
        ]
    )
    orch = Toolbox(rig.transport, rig.task(), profile=ORCHESTRATOR, peers=(research_peer(),))
    r = await run_task("Find the block", model=model, toolbox=orch)
    assert (r.status, r.spent) == ("done", PRICE)
    assert seen[0] == (ORCHESTRATOR.system_prompt, ["delegate_task", "budget_status"])
    assert "hiring specialist agents" not in RESEARCH.system_prompt


# ------------------------------------------------------------------------------------------- selling agent


class ChainFacilitator:
    """The seller's facilitator: verifies like the chain (buyer's FakeChain); settling uses the nonce."""

    def __init__(self, chain: FakeChain) -> None:
        self.chain = chain
        self.settled: list[dict[str, Any]] = []
        self.calls: list[str] = []

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request.url.path)
        req = FacilitatorRequest.model_validate_json(request.content)
        own = req.payment_requirements
        error, record = verify_payment(
            self.chain, req.payment_payload, price=own.amount_int, pay_to=own.pay_to
        )
        if request.url.path == "/verify":
            v = VerifyResponse(is_valid=error is None, invalid_reason=error, payer=ACCOUNT)
            return httpx.Response(200, text=v.model_dump_json(by_alias=True, exclude_none=True))
        if error is not None or record is None:
            s = SettleResponse(success=False, error_reason=error, transaction="", network=own.network)
        else:
            self.chain.used.add(record.pop("nonce"))
            self.settled.append(record)
            tx = "0x" + f"{len(self.settled):064x}"
            s = SettleResponse(success=True, transaction=tx, network=own.network, amount=own.amount)
        return httpx.Response(200, text=s.model_dump_json(by_alias=True, exclude_none=True))


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    r = Redis.from_url(REDIS_TEST_URL)
    try:
        await r.flushdb()
    except (OSError, ConnectionError, RedisConnectionError) as e:
        if os.environ.get("AGENTRAIL_REQUIRE_SERVICES") == "1":
            raise
        pytest.skip(f"Redis not available ({type(e).__name__})")
    yield r
    await r.aclose()


Job = Callable[[str, int], Awaitable[RunResult]]


class A2A:
    """Buyer rig (reaching the seller app), the seller app, and the seller's own rig (pays a merchant)."""

    def __init__(self, redis: Redis, clients: list[httpx.AsyncClient]) -> None:
        self.redis = redis
        self.clients = clients
        self.seller_rig = build_rig(clients, body='{"number": 42}')
        self.buyer_chain = FakeChain()
        self.facilitator = ChainFacilitator(self.buyer_chain)

    def seller_job(self) -> Job:
        async def job(task: str, budget: int) -> RunResult:
            model = ScriptedModel(
                [
                    Step(tool_calls=[("fetch_resource", {"url": f"http://{HOST}/paid", "max_price": None})]),
                    Step(text=f"answer to {task!r}: block 42"),
                ]
            )
            toolbox = Toolbox(self.seller_rig.transport, self.seller_rig.task(budget), profile=RESEARCH)
            return await run_task(task, model=model, toolbox=toolbox)

        return job

    def buyer(self, job: Job, cfg: SellerConfig | None = None) -> Rig:
        cfg = cfg or SellerConfig(
            name="research", description="Finds facts", price=SELLER_PRICE, job_budget=2_000
        )
        paywall = PaywallConfig(
            network=f"eip155:{CHAIN_ID}",
            asset=ASSET,
            asset_name="USDC",
            asset_version="2",
            pay_to=SELLER,
            public_base_url=f"http://{SELLER_HOST}",
        )
        fhttp = httpx.AsyncClient(
            base_url="http://fac", transport=httpx.MockTransport(self.facilitator.handle)
        )
        self.clients.append(fhttp)
        app = create_seller_app(cfg, paywall, job, FacilitatorClient("http://fac", None, fhttp), self.redis)
        http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app))
        self.clients.append(http)
        rig = build_rig(self.clients, mandate(hosts=[SELLER_HOST], pay_to=[SELLER]))
        rig.chain = self.buyer_chain
        rig.transport._chain = self.buyer_chain
        rig.transport._http = http
        return rig


@pytest.fixture
async def a2a(redis: Redis) -> AsyncIterator[A2A]:
    clients: list[httpx.AsyncClient] = []
    yield A2A(redis, clients)
    for c in clients:
        await c.aclose()


TASK_URL = f"http://{SELLER_HOST}/v1/task"


async def test_seller_card_and_challenge(a2a: A2A) -> None:
    buyer = a2a.buyer(a2a.seller_job())
    card = (await buyer.transport._http.get(f"http://{SELLER_HOST}/v1/card")).json()
    assert (card["payTo"], card["price"], card["endpoint"]) == (SELLER, str(SELLER_PRICE), TASK_URL)
    r = await buyer.transport._http.post(TASK_URL, json={"task": "x"})
    assert r.status_code == 402


async def test_agent_pays_agent_which_pays_a_merchant(a2a: A2A) -> None:
    buyer = a2a.buyer(a2a.seller_job())
    orch = Toolbox(
        buyer.transport,
        buyer.task(),
        profile=ORCHESTRATOR,
        peers=(Peer(name="research", url=TASK_URL, description="Finds facts"),),
    )
    out = json.loads(
        (
            await orch.run(
                "delegate_task", {"agent": "research", "task": "latest block", "max_price": SELLER_PRICE}
            )
        ).content
    )
    assert (out["status"], out["paid"]) == (200, SELLER_PRICE)
    answer = json.loads(out["untrusted_content"])
    assert answer["answer"] == "answer to 'latest block': block 42"
    assert answer["spent"] == PRICE
    # buyer -> seller settled through the facilitator; seller -> merchant by the seller's own transport
    assert a2a.facilitator.settled == [
        {"slot": 0, "value": SELLER_PRICE, "to": SELLER, "signer": a2a.facilitator.settled[0]["signer"]}
    ]
    assert [(s["to"], s["value"]) for s in a2a.seller_rig.api.settled] == [(MERCHANT, PRICE)]
    assert buyer.ledger.window(NOW) == (SELLER_PRICE, 1)


async def test_failed_job_is_not_charged_and_reconciles_away(a2a: A2A) -> None:
    async def failing(task: str, budget: int) -> RunResult:
        return RunResult("max_turns", "", 16, 0)

    buyer = a2a.buyer(failing)
    with pytest.raises(PaymentRefusedError, match="payment_outcome_unknown"):
        await buyer.transport.fetch(TASK_URL, method="POST", json_body={"task": "x"})
    assert a2a.facilitator.calls == ["/verify"]  # never settled
    (e,) = buyer.ledger.entries()
    assert e.status is Status.UNKNOWN  # the buyer cannot tell yet: counted until the authorization expires
    buyer.chain.now_s = expiry_of(e) + 1
    assert (await buyer.transport.reconcile())["released"] == 1


async def test_busy_seller_does_not_charge(a2a: A2A) -> None:
    gate = asyncio.Event()

    async def slow(task: str, budget: int) -> RunResult:
        await gate.wait()
        return RunResult("done", "ok", 1, 0)

    cfg = SellerConfig(name="research", description="d", price=SELLER_PRICE, job_budget=0, max_concurrent=1)
    buyer = a2a.buyer(slow, cfg)
    first = asyncio.create_task(buyer.transport.fetch(TASK_URL, method="POST", json_body={"task": "a"}))
    while not a2a.facilitator.calls:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    with pytest.raises(PaymentRefusedError, match="payment_outcome_unknown"):
        await buyer.transport.fetch(TASK_URL, method="POST", json_body={"task": "b"})
    gate.set()
    assert (await first).paid == SELLER_PRICE
    assert len(a2a.facilitator.settled) == 1


def test_seller_may_not_spend_more_than_it_is_paid() -> None:
    with pytest.raises(ValidationError, match="job_budget must not exceed price"):
        SellerConfig(name="r", description="d", price=1_000, job_budget=1_001)
    SellerConfig(name="r", description="d", price=1_000, job_budget=1_000)
