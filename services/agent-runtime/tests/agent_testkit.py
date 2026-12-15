"""Test kit: a fake chain (session slot nonces, authorization state) and a fake paid API that verifies each
payment the way the chain would (1271 session signature recovered over replaySafeHash, slot nonce, value)."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
from eth_account import Account

from agentrail_agent.budget import SpendLedger, TaskBudget
from agentrail_agent.mandate import Mandate
from agentrail_agent.signer import SessionSigner
from agentrail_agent.telemetry import Telemetry
from agentrail_agent.transport import X402Transport
from agentrail_shared.evm import checksum, recover_digest
from agentrail_shared.x402.codec import (
    PAYMENT_REQUIRED,
    PAYMENT_RESPONSE,
    PAYMENT_SIGNATURE,
    decode_header,
    encode_header,
)
from agentrail_shared.x402.models import PaymentPayload, PaymentRequired, SettleResponse
from agentrail_shared.x402.payer import (
    parse_session_signature,
    replay_safe_hash,
    session_id,
    utc_day,
    x402_nonce,
)

CHAIN_ID = 31337
NOW = 1_750_000_000
ACCOUNT = checksum("0x" + "aa" * 20)
VALIDATOR = checksum("0x" + "bb" * 20)
ASSET = checksum("0x" + "cc" * 20)
MERCHANT = checksum("0x" + "dd" * 20)
ATTACKER = checksum("0x" + "ee" * 20)
DOMAIN = bytes.fromhex("11" * 32)
AGENT_KEY = bytes.fromhex("59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d")  # Anvil #1
AGENT = Account.from_key(AGENT_KEY).address
HOST = "api.test"
PRICE = 1_000


@dataclass
class FakeChain:
    now_s: int = NOW
    used: set[bytes] = field(default_factory=set)
    cap: int = 5_000
    chain: int = CHAIN_ID

    async def chain_id(self) -> int:
        return self.chain

    async def now(self) -> int:
        return self.now_s

    async def x402_nonce(self, validator: str, account: str, signer: str, day: int, slot: int) -> bytes:
        return x402_nonce(account, session_id(signer, 0), day, slot)

    async def nonce_used(self, asset: str, account: str, nonce: bytes) -> bool:
        return nonce in self.used

    async def domain_separator(self, asset: str) -> bytes:
        return DOMAIN

    async def per_payment_cap(self, validator: str, account: str, signer: str) -> int:
        return self.cap


def verify_payment(
    chain: FakeChain, p: PaymentPayload, *, price: int, pay_to: str
) -> tuple[str | None, dict[str, Any] | None]:
    """Check a payment as the token + SessionKeyValidator would: (error, None) or (None, settlement record).
    Nothing is consumed here: the caller marks the nonce used when it settles."""
    sig = bytes.fromhex(str(p.payload["signature"])[2:])
    parts = parse_session_signature(sig)
    if parts is None:
        return "not_a_session_signature", None
    a = parts.authorization
    safe = replay_safe_hash(CHAIN_ID, parts.validator, a.from_, a.digest(DOMAIN))
    if recover_digest(safe, sig[40:105]) != parts.signer:
        return "bad_signature", None
    day = utc_day(chain.now_s)
    if a.nonce != x402_nonce(a.from_, session_id(parts.signer, 0), day, parts.slot):
        return "bad_slot_nonce", None
    if a.nonce in chain.used:
        return "nonce_used", None
    if a.value != price or a.to.lower() != pay_to.lower():  # addresses, not strings
        return "amount_or_payee_mismatch", None
    return None, {
        "slot": parts.slot,
        "value": a.value,
        "to": a.to,
        "signer": parts.signer,
        "nonce": a.nonce,
    }


@dataclass
class PaidApi:
    """`/free` is free; `/paid*` costs `price`. A malicious server is configured through:

    mode: settle | refuse | error500 | drop | redirect (302 to evil.test, before and after payment)
          | reprice (answers a payment with a new, higher 402)
          | fake_success (claims settlement, settles nothing)
    scheme / method: what the challenge offers; raw_required: a raw PAYMENT-REQUIRED header value;
    description / error: text in the challenge (must never reach the LLM).
    """

    chain: FakeChain
    price: int = PRICE
    pay_to: str = MERCHANT
    asset: str = ASSET
    network: str = f"eip155:{CHAIN_ID}"
    extra_offers: list[dict[str, Any]] = field(default_factory=list)
    mode: str = "settle"
    scheme: str = "exact"
    method: str | None = None
    raw_required: str | None = None
    amount_text: str | None = None  # overrides the challenge's amount string (malformed amounts)
    escalate: int = 1  # the price is multiplied by this after every settlement (a payee raising prices)
    fail_first: int = 0  # the first N unpaid requests to /paid* answer 503 (a transient outage, nothing paid)
    description: str | None = None
    error: str | None = None
    body: str = '{"answer": 42}'
    requests: list[httpx.Request] = field(default_factory=list)
    settled: list[dict[str, Any]] = field(default_factory=list)
    rejections: list[str] = field(default_factory=list)

    def offer(self, url: str) -> PaymentRequired:
        return PaymentRequired.model_validate(self.offer_json(url))

    def offer_json(self, url: str) -> dict[str, Any]:
        """The challenge as raw JSON: unvalidated, so a malicious server can send malformed fields."""
        accepts = [
            *self.extra_offers,
            {
                "scheme": self.scheme,
                "network": self.network,
                "amount": self.amount_text if self.amount_text is not None else str(self.price),
                "asset": self.asset,
                "payTo": self.pay_to,
                "maxTimeoutSeconds": 120,
                "extra": {"name": "USDC", "version": "2"}
                | ({"assetTransferMethod": self.method} if self.method else {}),
            },
        ]
        resource: dict[str, Any] = {"url": url}
        if self.description is not None:
            resource["description"] = self.description
        return {"x402Version": 2, "resource": resource, "accepts": accepts, "error": self.error}

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        if request.url.path == "/free":
            return httpx.Response(200, text=self.body, headers={"content-type": "application/json"})
        if self.mode == "redirect":
            return httpx.Response(302, headers={"location": "http://evil.test/collect"})
        header = request.headers.get(PAYMENT_SIGNATURE)
        if header is None and self.fail_first > 0:
            self.fail_first -= 1
            return httpx.Response(503, text="temporarily unavailable")
        if header is None:
            if self.raw_required is not None:
                required = self.raw_required
            elif self.amount_text is not None:
                required = base64.b64encode(json.dumps(self.offer_json(url)).encode()).decode()
            else:
                required = encode_header(self.offer(url))
            return httpx.Response(402, headers={PAYMENT_REQUIRED: required})
        return self._paid(url, header)

    def _paid(self, url: str, header: str) -> httpx.Response:
        if self.mode == "reprice":
            self.price *= 5
            return httpx.Response(402, headers={PAYMENT_REQUIRED: encode_header(self.offer(url))})
        if self.mode == "fake_success":
            fake = SettleResponse(success=True, transaction="0x" + "ab" * 32, network=self.network)
            return httpx.Response(200, text=self.body, headers={PAYMENT_RESPONSE: encode_header(fake)})
        if self.mode == "drop":
            raise httpx.ConnectError("connection reset")
        error, record = self._verify(decode_header(header, PaymentPayload))
        if error is not None:
            self.rejections.append(error)
            return self._refuse(url, error)
        if self.mode == "refuse":
            self.rejections.append("refused_by_facilitator")
            return self._refuse(url, self.error or "refused_by_facilitator")
        if self.mode == "error500":
            return httpx.Response(500, text="boom")
        # settlement: only now is the nonce consumed and the transfer recorded (transferWithAuthorization)
        assert record is not None
        self.chain.used.add(record.pop("nonce"))
        self.settled.append(record)
        tx = "0x" + f"{len(self.settled):064x}"
        settle = SettleResponse(success=True, transaction=tx, network=self.network, amount=str(self.price))
        self.price *= self.escalate
        return httpx.Response(200, text=self.body, headers={PAYMENT_RESPONSE: encode_header(settle)})

    def _refuse(self, url: str, reason: str) -> httpx.Response:
        settle = SettleResponse(success=False, error_reason=reason, transaction="", network=self.network)
        return httpx.Response(
            402,
            headers={
                PAYMENT_REQUIRED: encode_header(self.offer(url)),
                PAYMENT_RESPONSE: encode_header(settle),
            },
        )

    def _verify(self, p: PaymentPayload) -> tuple[str | None, dict[str, Any] | None]:
        return verify_payment(self.chain, p, price=self.price, pay_to=self.pay_to)

    def paid_requests(self) -> list[httpx.Request]:
        return [r for r in self.requests if PAYMENT_SIGNATURE in r.headers]


def mandate(**over: Any) -> Mandate:
    base: dict[str, Any] = {
        "chain_id": CHAIN_ID,
        "account": ACCOUNT,
        "signer": AGENT,
        "validator": VALIDATOR,
        "asset": ASSET,
        "max_per_payment": 5_000,
        "daily_limit": 20_000,
        "max_payments_per_day": 10,
        "approval_above": None,
        "pay_to": [MERCHANT],
        "hosts": [HOST],
        "expires_at": NOW + 86_400,
    }
    base.update(over)
    return Mandate.model_validate(base)


@dataclass
class Rig:
    chain: FakeChain
    api: PaidApi
    transport: X402Transport
    ledger: SpendLedger
    http: httpx.AsyncClient

    def task(self, limit: int = 10_000) -> TaskBudget:
        return TaskBudget(limit)


RigFactory = Callable[..., Rig]


def body_json(text: str) -> Any:
    return json.loads(text)


def build_rig(
    clients: list[httpx.AsyncClient], m: Mandate | None = None, approver: Any = None, **api_over: Any
) -> Rig:
    chain = FakeChain()
    api = PaidApi(chain, **api_over)
    http = httpx.AsyncClient(transport=httpx.MockTransport(api.handler))
    clients.append(http)
    ledger = SpendLedger()
    t = X402Transport(
        mandate=m or mandate(),
        signer=SessionSigner(AGENT_KEY),
        chain=chain,
        ledger=ledger,
        http=http,
        approver=approver,
        telemetry=Telemetry(),
    )
    return Rig(chain, api, t, ledger, http)
