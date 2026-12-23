"""x402 transport: fetch a resource and pay for it within the mandate (ADR-039).

Flow for one `fetch(url)`:
1. The host must be on the mandate's allowlist before any request is sent (the LLM picks URLs, so this also
   keeps it from reaching arbitrary servers).
2. A 402 challenge's `exact` / eip3009 requirement on the mandate's network and asset becomes a
   PaymentIntent.
3. Under the ledger lock: mandate check, risk checks (risk.py, ADR-040: may only refuse), then reserve the
   amount (rolling 24h ledger and task budget).
4. Above the approval threshold a human approves it (or it is released and refused).
5. A free session slot for the chain's UTC day (ADR-036) is chosen: not used on-chain, not in flight here.
6. The session key signs; the request is retried with PAYMENT-SIGNATURE.
7. Settled (2xx + successful PAYMENT-RESPONSE): commit. Refused with a 402: release (no funds moved).
   Anything unobservable (transport error, 5xx) or undecided (a 402 that says the settlement may still
   land, ADR-056): the reservation stays counted as *unknown* until
   `reconcile()` finds the authorization used on-chain (settled) or expired unused (released).

`fetch` also sends POST requests with a JSON body (agent-to-agent tasks); the paid retry resends it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, NoReturn

import httpx

from agentrail_agent.approvals import Approver, DenyAll
from agentrail_agent.budget import SpendLedger, Status, TaskBudget
from agentrail_agent.chain import ChainReader
from agentrail_agent.mandate import (
    SUPPORTED_METHOD,
    SUPPORTED_SCHEME,
    Mandate,
    PaymentIntent,
    Reason,
    Verdict,
    evaluate,
    host_allowed,
)
from agentrail_agent.risk import assess
from agentrail_agent.signer import SessionSigner
from agentrail_agent.telemetry import Telemetry
from agentrail_shared.evm import checksum
from agentrail_shared.x402 import errors
from agentrail_shared.x402.codec import (
    PAYMENT_REQUIRED,
    PAYMENT_RESPONSE,
    PAYMENT_SIGNATURE,
    HeaderDecodeError,
    decode_header,
    encode_header,
)
from agentrail_shared.x402.models import PaymentPayload, PaymentRequired, PaymentRequirements, SettleResponse
from agentrail_shared.x402.payer import Authorization, exact_payload, utc_day

MAX_BODY_BYTES = 256 * 1024
UNDECIDED = frozenset({errors.SETTLEMENT_PENDING, errors.UNEXPECTED_SETTLE})
"""Settle errors after which the facilitator may still settle the payment."""
VALID_AFTER_SKEW_S = 60


class PaymentRefusedError(Exception):
    """The runtime refused to pay (mandate, budget, approval, no slot) or the server refused the payment."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class _Request:
    method: str
    content: bytes | None

    @property
    def headers(self) -> dict[str, str]:
        return {"content-type": "application/json"} if self.content is not None else {}


@dataclass(frozen=True)
class _Reserved:
    """A payment that passed the mandate, holds budget and has a session slot: ready to sign."""

    url: str
    request: _Request
    req: PaymentRequirements
    required: PaymentRequired
    intent: PaymentIntent
    ident: str
    task: TaskBudget | None
    now: int
    day: int
    slot: int
    nonce: bytes


@dataclass(frozen=True)
class FetchResult:
    status: int
    body: str
    content_type: str
    paid: int = 0
    tx: str | None = None


class X402Transport:
    def __init__(
        self,
        *,
        mandate: Mandate,
        signer: SessionSigner,
        chain: ChainReader,
        ledger: SpendLedger,
        http: httpx.AsyncClient,
        approver: Approver | None = None,
        telemetry: Telemetry | None = None,
    ) -> None:
        if checksum(signer.address) != mandate.signer:
            raise ValueError("session key does not match the mandate's signer")
        self.mandate = mandate
        self._signer = signer
        self._chain = chain
        self.ledger = ledger
        self._http = http
        self._approver = approver or DenyAll()
        self.telemetry = telemetry or Telemetry()
        self._in_flight: set[tuple[int, int]] = set()  # (day, slot) signed by this process, outcome pending

    async def fetch(
        self,
        url: str,
        *,
        task: TaskBudget | None = None,
        price_cap: int | None = None,
        method: str = "GET",
        json_body: dict[str, Any] | None = None,
    ) -> FetchResult:
        if not host_allowed(self.mandate, url):
            self._refused(Reason.HOST_NOT_ALLOWED, url)
        if method not in ("GET", "POST"):
            raise ValueError(f"unsupported method {method}")
        content = json.dumps(json_body, separators=(",", ":")).encode() if json_body is not None else None
        request = _Request(method, content)
        first = await self._send(url, request, {})
        if first.status_code != 402:  # noqa: PLR2004
            return _result(first)
        req, required = self._requirement(first)
        intent = PaymentIntent(
            url=url,
            pay_to=req.pay_to,
            asset=req.asset,
            network=req.network,
            amount=req.amount_int,
            scheme=req.scheme,
            method=req.extra_str("assetTransferMethod") or SUPPORTED_METHOD,
        )
        ident, now, verdict = await self._reserve(intent, task, price_cap)
        try:
            if verdict is Verdict.APPROVE:
                approved = await self._approver.decide(intent)
                self.telemetry.event("approval", url=url, amount=intent.amount, approved=approved)
                if not approved:
                    raise PaymentRefusedError("approval_denied", url)  # noqa: TRY301
            day = utc_day(now)
            slot, nonce = await self._free_slot(day, now)
        except BaseException:
            self._release(ident, task)
            raise
        self._in_flight.add((day, slot))
        try:
            return await self._pay(
                _Reserved(url, request, req, required, intent, ident, task, now, day, slot, nonce)
            )
        finally:
            self._in_flight.discard((day, slot))

    # ------------------------------------------------------------------------------------------- steps

    def _requirement(self, resp: httpx.Response) -> tuple[PaymentRequirements, PaymentRequired]:
        header = resp.headers.get(PAYMENT_REQUIRED)
        if header is None:
            self._refused(Reason.UNSUPPORTED_SCHEME, "402 without PAYMENT-REQUIRED")
        try:
            required = decode_header(header, PaymentRequired)
        except HeaderDecodeError as e:
            raise PaymentRefusedError("bad_challenge", str(e)) from e
        m = self.mandate
        for r in required.accepts:
            method = r.extra_str("assetTransferMethod") or SUPPORTED_METHOD
            if (
                r.scheme == SUPPORTED_SCHEME
                and method == SUPPORTED_METHOD
                and r.network == m.network
                and checksum(r.asset) == m.asset
            ):
                return r, required
        self._refused(Reason.UNSUPPORTED_SCHEME, "no exact/eip3009 offer on the mandate's network and asset")

    async def _reserve(
        self, intent: PaymentIntent, task: TaskBudget | None, price_cap: int | None
    ) -> tuple[str, int, Verdict]:
        now = await self._chain.now()
        async with self.ledger.lock:
            spent, count = self.ledger.window(now)
            decision = evaluate(
                self.mandate,
                intent,
                now=now,
                spent_24h=spent,
                count_24h=count,
                task_remaining=task.remaining if task else None,
                price_cap=price_cap,
            )
            self.telemetry.event(
                "payment_decision",
                url=intent.url,
                amount=intent.amount,
                pay_to=intent.pay_to,
                verdict=decision.verdict.value,
                reason=decision.reason.value,
            )
            if decision.verdict is Verdict.DENY:
                self._refused(decision.reason, intent.url)
            risk = assess(
                self.mandate.risk,
                pay_to=intent.pay_to,
                amount=intent.amount,
                now=now,
                history=self.ledger.entries(),
            )
            if risk is not None:
                self.telemetry.event("risk_refused", url=intent.url, amount=intent.amount, reason=risk.value)
                self.telemetry.payments.inc({"outcome": f"refused_{risk.value}"})
                raise PaymentRefusedError(risk.value, intent.url)
            ident = self.ledger.reserve(intent.amount, now, pay_to=checksum(intent.pay_to))
            if task is not None:
                task.hold(ident, intent.amount)
        return ident, now, decision.verdict

    async def _free_slot(self, day: int, now: int) -> tuple[int, bytes]:
        """First slot of `day` that is not in flight here, not held by an unknown payment that could still
        settle (so reconciliation can attribute a used nonce to exactly one payment) and not used on-chain."""
        m = self.mandate
        pending = {
            e.nonce
            for e in self.ledger.entries()
            if e.status is not Status.SETTLED and e.nonce is not None and (e.valid_before or 0) >= now
        }
        for slot in range(m.max_payments_per_day):
            if (day, slot) in self._in_flight:
                continue
            nonce = await self._chain.x402_nonce(m.validator, m.account, m.signer, day, slot)
            if "0x" + nonce.hex() in pending:
                continue
            if not await self._chain.nonce_used(m.asset, m.account, nonce):
                return slot, nonce
        raise PaymentRefusedError("no_free_slot", "the session's payments for today are used up")

    async def _pay(self, r: _Reserved) -> FetchResult:
        m = self.mandate
        url, req, intent, ident, task, day, slot = r.url, r.req, r.intent, r.ident, r.task, r.day, r.slot
        try:
            domain = await self._chain.domain_separator(m.asset)
        except BaseException:
            self._release(ident, task)
            raise
        auth = Authorization(
            m.account,
            checksum(req.pay_to),
            intent.amount,
            r.now - VALID_AFTER_SKEW_S,
            r.now + req.max_timeout_seconds,
            r.nonce,
        )
        sig = self._signer.sign_x402(
            chain_id=m.chain_id, validator=m.validator, auth=auth, slot=slot, token_domain_separator=domain
        )
        payload = PaymentPayload(
            x402Version=2, resource=r.required.resource, accepted=req, payload=exact_payload(auth, sig).wire()
        )
        self.ledger.signed(ident, r.nonce, auth.valid_before)
        try:
            resp = await self._send(url, r.request, {PAYMENT_SIGNATURE: encode_header(payload)})
        except httpx.HTTPError as e:
            self._unknown(ident, task, url, f"transport error: {type(e).__name__}")
            raise PaymentRefusedError("payment_outcome_unknown", type(e).__name__) from e
        settle = _settle(resp)
        if resp.is_success and settle is not None and settle.success:
            self.ledger.settle(ident, settle.transaction)
            if task is not None:
                task.spend(ident)
            self.telemetry.payments.inc({"outcome": "settled"})
            self.telemetry.paid.inc(amount=intent.amount)
            self.telemetry.event(
                "payment_settled", url=url, amount=intent.amount, tx=settle.transaction, day=day, slot=slot
            )
            return _result(resp, paid=intent.amount, tx=settle.transaction)
        if settle is not None and settle.error_reason in UNDECIDED:
            why = _code(settle.error_reason)
            self._unknown(ident, task, url, why)
            raise PaymentRefusedError("payment_outcome_unknown", why)
        if resp.status_code == 402:  # noqa: PLR2004
            self._release(ident, task)
            reason = _code((settle.error_reason if settle else None) or _challenge_error(resp))
            self.telemetry.payments.inc({"outcome": "refused_by_server"})
            self.telemetry.event("payment_refused_by_server", url=url, amount=intent.amount, reason=reason)
            raise PaymentRefusedError("server_refused_payment", reason)
        self._unknown(ident, task, url, f"HTTP {resp.status_code}")
        raise PaymentRefusedError("payment_outcome_unknown", f"HTTP {resp.status_code}")

    async def chain_now(self) -> int:
        """The chain's latest block time: budgets and limits are measured in chain time."""
        return await self._chain.now()

    async def reconcile(self) -> dict[str, int]:
        """Resolve *unknown* payments from the chain: the token's `authorizationState` says whether the
        signed authorization was used (settled) and, once it has expired, that it never will be (released).
        """
        m = self.mandate
        now = await self._chain.now()
        out = {"settled": 0, "released": 0, "still_unknown": 0}
        for e in self.ledger.entries():
            if e.status is not Status.UNKNOWN:
                continue
            if e.nonce is None or e.valid_before is None:
                out["still_unknown"] += 1
                continue
            if await self._chain.nonce_used(m.asset, m.account, bytes.fromhex(e.nonce[2:])):
                self.ledger.settle(e.id, None)
                out["settled"] += 1
            elif now > e.valid_before:
                self.ledger.release(e.id)
                out["released"] += 1
            else:
                out["still_unknown"] += 1
        self.telemetry.event("reconciled", **out)
        return out

    # ------------------------------------------------------------------------------------------- helpers

    async def _send(self, url: str, r: _Request, headers: dict[str, str]) -> httpx.Response:
        return await self._http.request(
            r.method, url, content=r.content, headers=r.headers | headers, follow_redirects=False
        )

    def _release(self, ident: str, task: TaskBudget | None) -> None:
        self.ledger.release(ident)
        if task is not None:
            task.drop(ident)

    def _unknown(self, ident: str, task: TaskBudget | None, url: str, why: str) -> None:
        self.ledger.mark_unknown(ident)
        if task is not None:
            task.spend(ident)  # assume spent: never let an unobserved payment free up budget
        self.telemetry.payments.inc({"outcome": "unknown"})
        self.telemetry.event("payment_unknown", url=url, why=why)

    def _refused(self, reason: Reason, detail: str) -> NoReturn:
        self.telemetry.payments.inc({"outcome": f"refused_{reason.value}"})
        raise PaymentRefusedError(reason.value, detail)


_CODE = re.compile(r"[a-z0-9_]{1,64}")


def _code(text: str | None) -> str:
    """Server-supplied refusal text reaches the LLM: only a short machine code passes, never free text."""
    return text if text is not None and _CODE.fullmatch(text) else "refused"


def _settle(resp: httpx.Response) -> SettleResponse | None:
    header = resp.headers.get(PAYMENT_RESPONSE)
    if header is None:
        return None
    try:
        return decode_header(header, SettleResponse)
    except HeaderDecodeError:
        return None


def _challenge_error(resp: httpx.Response) -> str | None:
    header = resp.headers.get(PAYMENT_REQUIRED)
    if header is None:
        return None
    try:
        return decode_header(header, PaymentRequired).error
    except HeaderDecodeError:
        return None


def _result(resp: httpx.Response, *, paid: int = 0, tx: str | None = None) -> FetchResult:
    body = resp.content[:MAX_BODY_BYTES].decode("utf-8", errors="replace")
    return FetchResult(resp.status_code, body, resp.headers.get("content-type", ""), paid, tx)
