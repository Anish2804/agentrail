"""Compute Buyer (ADR-045): buy one inference job from a staked provider on the ComputeMarketplace.

Flow: quote from the provider's worker (HTTP) -> every quote field checked locally and against the chain ->
ONE session-key UserOp batching `USDC.transfer(marketplace, price)` + `createJob(quote, sig)` (ADR-044 surplus
funding; never split) -> job id from the `JobCreated` log -> input posted to the worker -> output fetched and
accepted only if keccak256(output) equals the receipt's outputHash on-chain.

Policy (a `ComputeMandate`, stricter than the on-chain session, checked at startup): providers are hired by
name only (address pinned in the mandate), models are allowlisted, price per job and a rolling 24h limit and
count are capped (the shared `SpendLedger`). The price comes from the signed quote and is checked against the
mandate; nothing here takes an amount, address or calldata from an LLM. The `run_inference` tool (ADR-046) can
only add a lower price cap and charges the task budget.
"""

from __future__ import annotations

import asyncio
import base64
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Final

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from agentrail_agent.budget import SpendLedger, TaskBudget
from agentrail_agent.signer import SessionSigner
from agentrail_shared.compute import (
    QUOTE_TUPLE,
    MarketplaceReader,
    SignedQuote,
    Status,
    create_job_data,
    input_hash,
    model_id,
    output_hash,
    quote_signer,
    transfer_data,
)
from agentrail_shared.evm import (
    Rpc,
    abi_decode,
    checksum,
    encode_call,
    hex_to_bytes,
    keccak,
    same_address,
    selector,
    to_hex,
)
from agentrail_shared.userop import (
    BundlerClient,
    BundlerError,
    Call,
    UserOp,
    session_call_data,
    user_op_hash,
)

log = logging.getLogger("agentrail.agent")

JOB_CREATED_TOPIC: Final = keccak(
    b"JobCreated(uint256,address,address,bytes32,bytes32,uint256,uint256,uint256)"
)
CREATE_JOB_SELECTOR: Final = selector(f"createJob({QUOTE_TUPLE},bytes)")
MAX_INPUT_BYTES: Final = 64 * 1024
GAS_HEADROOM_PCT: Final = 120


class ComputeRefusedError(Exception):
    """The buyer refused before any funds could move (or the provider's result failed verification)."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


class ComputeStartupError(Exception):
    pass


class ComputeProvider(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    url: str = Field(pattern=r"^https?://[^/@\s]+(/.*)?$", max_length=2048)
    address: str

    @field_validator("address")
    @classmethod
    def _address(cls, v: str) -> str:
        return checksum(v)


class ComputeMandate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    chain_id: int = Field(gt=0)
    account: str
    signer: str
    validator: str
    entry_point: str = "0x0000000071727De22E5E9d8BAf0edAc6f37da032"
    marketplace: str
    asset: str
    providers: dict[str, ComputeProvider] = Field(min_length=1)
    models: frozenset[str] = Field(min_length=1)
    max_price_per_job: int = Field(gt=0)
    daily_limit: int = Field(gt=0)
    max_jobs_per_day: int = Field(gt=0, le=1024)
    max_job_ttl_s: int = Field(default=3600, gt=0, le=86_400)
    expires_at: int = Field(gt=0)
    # challenger bots told about every job (ADR-048); they see its input: name only services you trust
    auditors: tuple[Annotated[str, Field(pattern=r"^https?://[^/@\s]+(/.*)?$", max_length=2048)], ...] = ()

    @field_validator("chain_id")
    @classmethod
    def _testnet(cls, v: int) -> int:
        if v not in (31337, 84532):
            raise ValueError("chain_id must be 31337 (Anvil) or 84532 (Base Sepolia)")
        return v

    @field_validator("account", "signer", "validator", "entry_point", "marketplace", "asset")
    @classmethod
    def _addr(cls, v: str) -> str:
        return checksum(v)


@dataclass(frozen=True)
class SessionView:
    token: str
    max_per_tx: int
    daily_limit: int
    max_tx_per_day: int
    active: bool
    recipient_ok: bool
    call_ok: bool


async def read_session(rpc: Rpc, m: ComputeMandate) -> SessionView:
    async def call(sig: str, types: list[str], args: list[object], out: list[str]) -> tuple[Any, ...]:
        return abi_decode(out, await rpc.call(m.validator, encode_call(sig, types, args)))

    (s,) = await call(
        "sessionOf(address,address)",
        ["address", "address"],
        [m.account, m.signer],
        ["(uint48,uint48,address,uint128,uint128,uint32,bool,bool,uint64,uint64)"],
    )
    (active,) = await call(
        "isSessionActive(address,address)", ["address", "address"], [m.account, m.signer], ["bool"]
    )
    (recipient_ok,) = await call(
        "isRecipientAllowed(address,address,address)",
        ["address", "address", "address"],
        [m.account, m.signer, m.marketplace],
        ["bool"],
    )
    (call_ok,) = await call(
        "isCallAllowed(address,address,address,bytes4)",
        ["address", "address", "address", "bytes4"],
        [m.account, m.signer, m.marketplace, CREATE_JOB_SELECTOR],
        ["bool"],
    )
    return SessionView(
        str(s[2]), int(s[3]), int(s[4]), int(s[5]), bool(active), bool(recipient_ok), bool(call_ok)
    )


def check_mandate_against_session(m: ComputeMandate, s: SessionView, chain_id: int, signer: str) -> None:
    """A mandate may only be stricter than the on-chain session (raises ComputeStartupError)."""
    problems = [
        (chain_id == m.chain_id, f"RPC chain {chain_id} != mandate chain {m.chain_id}"),
        (same_address(signer, m.signer), "keystore key is not the mandate's session signer"),
        (s.active, "session is not active on-chain"),
        (same_address(s.token, m.asset), "session token differs from the mandate asset"),
        (m.max_price_per_job <= s.max_per_tx, f"max_price_per_job > on-chain maxPerTx {s.max_per_tx}"),
        (m.daily_limit <= s.daily_limit, f"daily_limit > on-chain dailyLimit {s.daily_limit}"),
        (
            m.max_jobs_per_day <= s.max_tx_per_day,
            f"max_jobs_per_day > on-chain maxTxPerDay {s.max_tx_per_day}",
        ),
        (s.recipient_ok, "the session may not pay the marketplace"),
        (s.call_ok, "the session may not call createJob on the marketplace"),
    ]
    for ok, msg in problems:
        if not ok:
            raise ComputeStartupError(msg)


@dataclass(frozen=True)
class ComputeResult:
    job_id: int
    provider: str
    model: str
    price: int
    output: bytes
    output_hash: str
    user_op_hash: str
    create_tx: str
    receipt_tx: str | None

    def to_json(self) -> dict[str, Any]:
        return {
            "status": "done",
            "jobId": self.job_id,
            "provider": self.provider,
            "model": self.model,
            "price": self.price,
            "output": self.output.decode(errors="replace"),
            "outputHash": self.output_hash,
            "userOpHash": self.user_op_hash,
            "createTx": self.create_tx,
            "receiptTx": self.receipt_tx,
        }


class ComputeBuyer:
    def __init__(
        self,
        mandate: ComputeMandate,
        signer: SessionSigner,
        rpc: Rpc,
        bundler: BundlerClient,
        ledger: SpendLedger,
        *,
        http: httpx.AsyncClient | None = None,
        result_timeout_s: float = 120.0,
        poll_s: float = 0.5,
    ) -> None:
        self.m = mandate
        self._signer = signer
        self._rpc = rpc
        self._bundler = bundler
        self.ledger = ledger
        self._http = http or httpx.AsyncClient(timeout=15.0, follow_redirects=False)
        self._market = MarketplaceReader(rpc, mandate.marketplace)
        self._result_timeout_s = result_timeout_s
        self._poll_s = poll_s
        # how long a paid job may stay unknown to a service whose RPC is behind
        self._visible_s = min(15.0, result_timeout_s)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def now(self) -> int:
        return int((await self._rpc.latest_block())["timestamp"], 16)

    async def startup_check(self) -> None:
        s = await read_session(self._rpc, self.m)
        check_mandate_against_session(self.m, s, await self._rpc.chain_id(), self._signer.address)

    # ------------------------------------------------------------------ the purchase

    async def buy(
        self,
        provider_name: str,
        model: str,
        data: bytes,
        *,
        price_cap: int | None = None,
        task: TaskBudget | None = None,
    ) -> ComputeResult:
        """`price_cap` can only lower the mandate's price limit; `task` is charged like an x402 payment."""
        prov = self.m.providers.get(provider_name)
        if prov is None:
            raise ComputeRefusedError("unknown_provider", provider_name)
        if model not in self.m.models:
            raise ComputeRefusedError("model_not_allowed", model)
        if not 0 < len(data) <= MAX_INPUT_BYTES:
            raise ComputeRefusedError("bad_input", f"input must be 1..{MAX_INPUT_BYTES} bytes")
        now = await self.now()
        if now >= self.m.expires_at:
            raise ComputeRefusedError("mandate_expired")
        sq = await self._quote(prov, model, data)
        await self._check_quote(sq, prov, model, data, now)
        price = sq.quote.price
        if price_cap is not None and price > price_cap:
            raise ComputeRefusedError("over_max_price", f"price {price} > max_price {price_cap}")
        ident = await self._reserve(price, now, task)
        try:
            op_hash, tx, job_id = await self._create_job(sq)
        except ComputeRefusedError:
            self.ledger.release(ident)
            if task is not None:
                task.drop(ident)
            raise
        except Exception:
            self.ledger.mark_unknown(ident)  # the op may still land: count it as spent
            if task is not None:
                task.spend(ident)  # never let an unobserved payment free up budget
            raise
        self.ledger.settle(ident, tx)
        if task is not None:
            task.spend(ident)
        await self._notify_auditors(job_id, data)
        output, receipt_tx = await self._result(prov, job_id, data)
        return ComputeResult(
            job_id=job_id,
            provider=provider_name,
            model=model,
            price=price,
            output=output,
            output_hash=to_hex(output_hash(output)),
            user_op_hash=to_hex(op_hash),
            create_tx=tx,
            receipt_tx=receipt_tx,
        )

    async def _notify_auditors(self, job_id: int, data: bytes) -> None:
        """Best effort, before the result, so a withheld output is audited too. Never fails the job."""
        body = {"jobId": job_id, "input": base64.b64encode(data).decode()}

        async def tell(url: str) -> None:
            try:
                r = await self._post_job(f"{url.rstrip('/')}/v1/audits", body, timeout=5.0)
                if r.status_code != 202:  # noqa: PLR2004
                    log.warning("auditor %s: HTTP %s for job %s", url, r.status_code, job_id)
            except httpx.HTTPError as e:
                log.warning("auditor %s: %s for job %s", url, type(e).__name__, job_id)

        await asyncio.gather(*(tell(u) for u in self.m.auditors))

    async def _reserve(self, price: int, now: int, task: TaskBudget | None) -> str:
        """Check the rolling limits and the task budget, then reserve: counted from here on."""
        async with self.ledger.lock:
            spent, count = self.ledger.window(now)
            if spent + price > self.m.daily_limit:
                raise ComputeRefusedError("daily_limit", f"{spent} + {price} > {self.m.daily_limit}")
            if count + 1 > self.m.max_jobs_per_day:
                raise ComputeRefusedError("daily_count", f"{count} jobs in the last 24h")
            if task is not None and price > task.remaining:
                raise ComputeRefusedError("task_budget", f"price {price} > task budget left {task.remaining}")
            ident = self.ledger.reserve(price, now, pay_to=self.m.marketplace)
            if task is not None:
                task.hold(ident, price)
            return ident

    async def _quote(self, prov: ComputeProvider, model: str, data: bytes) -> SignedQuote:
        body = {"buyer": self.m.account, "model": model, "input": base64.b64encode(data).decode()}
        r = await self._http.post(f"{prov.url.rstrip('/')}/v1/quotes", json=body)
        if r.status_code != 200:  # noqa: PLR2004
            raise ComputeRefusedError("quote_failed", f"HTTP {r.status_code}")
        try:
            return SignedQuote.model_validate(r.json())
        except (ValidationError, ValueError) as e:
            raise ComputeRefusedError("bad_quote", "malformed quote") from e

    async def _check_quote(
        self, sq: SignedQuote, prov: ComputeProvider, model: str, data: bytes, now: int
    ) -> None:
        q = sq.quote
        p = await self._market.provider(prov.address)
        checks = [
            (same_address(q.provider, prov.address), "quote is for another provider"),
            (same_address(q.buyer, self.m.account), "quote is for another buyer"),
            (hex_to_bytes(q.model_id) == model_id(model), "quote names another model"),
            (hex_to_bytes(q.input_hash) == input_hash(data), "quote covers other input"),
            (q.price <= self.m.max_price_per_job, f"price {q.price} > max_price_per_job"),
            (q.expiry > now, "quote expired"),
            (now < q.deadline <= now + self.m.max_job_ttl_s, "deadline outside the mandate"),
            (p.active, "provider inactive on-chain"),
            (
                same_address(quote_signer(sq, self.m.chain_id, self.m.marketplace) or "", p.signer),
                "quote not signed by the provider's on-chain signer",
            ),
        ]
        for ok, msg in checks:
            if not ok:
                raise ComputeRefusedError("bad_quote", msg)

    async def _create_job(self, sq: SignedQuote) -> tuple[bytes, str, int]:
        calls = [
            Call(self.m.asset, transfer_data(self.m.marketplace, sq.quote.price)),
            Call(self.m.marketplace, create_job_data(sq)),
        ]
        (nonce,) = abi_decode(
            ["uint256"],
            await self._rpc.call(
                self.m.entry_point,
                encode_call("getNonce(address,uint192)", ["address", "uint192"], [self.m.account, 0]),
            ),
        )
        block = await self._rpc.latest_block()
        tip = await self._rpc.max_priority_fee()
        op = UserOp(
            sender=self.m.account,
            nonce=int(nonce),
            call_data=session_call_data(calls),
            call_gas_limit=600_000,
            verification_gas_limit=400_000,
            pre_verification_gas=100_000,
            max_fee_per_gas=int(block["baseFeePerGas"], 16) * 2 + tip,
            max_priority_fee_per_gas=tip,
        )
        # Estimate with a REAL signature over the estimation op itself: a dummy fails the signer check early
        # and under-measures the session policy path (AA26). The final op is signed again below.
        h0 = user_op_hash(op, self.m.chain_id, self.m.entry_point)
        op = op.with_(signature=self._signer.sign_user_op(self.m.validator, h0))
        try:
            est = await self._bundler.estimate(op)
        except (BundlerError, httpx.HTTPError) as e:  # nothing was sent
            raise ComputeRefusedError("estimate_failed", str(e)[:200]) from e
        # Verification: 2x the estimate (the bundler under-estimates session validation; unused verification
        # gas is not charged in v0.7). preVerificationGas varies with the signature zero bytes: 10% margin.
        op = op.with_(
            pre_verification_gas=est.pre_verification_gas * 110 // 100,
            verification_gas_limit=est.verification_gas_limit * 2,
            call_gas_limit=est.call_gas_limit * GAS_HEADROOM_PCT // 100,
        )
        h = user_op_hash(op, self.m.chain_id, self.m.entry_point)
        op = op.with_(signature=self._signer.sign_user_op(self.m.validator, h))
        try:
            sent = await self._bundler.send(op)
        except BundlerError as e:  # rejected: not in the mempool, nothing can move
            raise ComputeRefusedError("op_rejected", e.message[:200]) from e
        if sent != h:
            raise RuntimeError("bundler returned a different userOpHash")
        got = await self._bundler.wait(h)
        if not got.success:
            raise ComputeRefusedError("create_job_reverted", got.reason or "")
        receipt = await self._rpc.receipt(got.tx_hash)
        end = asyncio.get_running_loop().time() + self._visible_s
        while receipt is None and asyncio.get_running_loop().time() < end:
            await asyncio.sleep(self._poll_s)  # our RPC may be a block behind the bundler's
            receipt = await self._rpc.receipt(got.tx_hash)
        if receipt is None:
            raise RuntimeError("no transaction receipt for the bundle")
        for log in receipt.logs:
            topics = log.get("topics") or []
            if (
                same_address(str(log.get("address")), self.m.marketplace)
                and len(topics) >= 1
                and hex_to_bytes(topics[0]) == JOB_CREATED_TOPIC
            ):
                job_id = int(topics[1], 16)
                buyer = "0x" + str(topics[2])[-40:]
                if same_address(buyer, self.m.account):
                    return h, got.tx_hash, job_id
        raise RuntimeError("JobCreated log not found in the bundle")

    async def _post_job(
        self, url: str, body: Mapping[str, object], *, timeout: float = 15.0
    ) -> httpx.Response:
        """Tells a service about a paid job. 404: it does not see the job on-chain yet, so ask again."""
        loop = asyncio.get_running_loop()
        end = loop.time() + self._visible_s
        r = await self._http.post(url, json=body, timeout=timeout)
        while r.status_code == 404 and loop.time() < end:  # noqa: PLR2004
            await asyncio.sleep(self._poll_s)
            r = await self._http.post(url, json=body, timeout=timeout)
        return r

    async def _result(self, prov: ComputeProvider, job_id: int, data: bytes) -> tuple[bytes, str | None]:
        base = prov.url.rstrip("/")
        body = {"jobId": job_id, "input": base64.b64encode(data).decode()}
        r = await self._post_job(f"{base}/v1/jobs", body)
        if r.status_code != 202:  # noqa: PLR2004
            raise ComputeRefusedError(
                "job_rejected", f"HTTP {r.status_code} (escrow reclaimable after the deadline)"
            )
        loop = asyncio.get_running_loop()
        end = loop.time() + self._result_timeout_s
        claimed = False
        while loop.time() < end:
            got = await self._http.get(f"{base}/v1/jobs/{job_id}")
            rec = got.json() if got.status_code == 200 else {}  # noqa: PLR2004
            if rec.get("state") in ("submitted", "finalized") and rec.get("output"):
                output = base64.b64decode(rec["output"])
                job = await self._market.job(job_id)
                if job.status not in (Status.SUBMITTED, Status.FINALIZED):
                    claimed = True  # only the provider says so: wait until the chain does too
                    await asyncio.sleep(self._poll_s)
                    continue
                if output_hash(output) != job.output_hash:
                    raise ComputeRefusedError("output_mismatch", "output does not match the on-chain receipt")
                return output, rec.get("receiptTx")
            if rec.get("state") == "failed":
                raise ComputeRefusedError(
                    "job_failed", "provider failed the job (escrow reclaimable after the deadline)"
                )
            await asyncio.sleep(self._poll_s)
        if claimed:
            raise ComputeRefusedError("unverified_result", "no receipt on-chain")
        raise ComputeRefusedError("result_timeout", f"no result after {self._result_timeout_s}s")
