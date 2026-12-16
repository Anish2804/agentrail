"""Compute Buyer (ADR-045): mandate vs session, quote checks, limits, one batched op, verified output."""

from __future__ import annotations

import base64
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

import httpx
import pytest

from agentrail_agent.budget import SpendLedger
from agentrail_agent.compute import (
    CREATE_JOB_SELECTOR,
    JOB_CREATED_TOPIC,
    ComputeBuyer,
    ComputeMandate,
    ComputeRefusedError,
    ComputeStartupError,
    SessionView,
    check_mandate_against_session,
)
from agentrail_agent.signer import SessionSigner
from agentrail_shared.compute import (
    QUOTE_TUPLE,
    Quote,
    SignedQuote,
    input_hash,
    model_id,
    output_hash,
    quote_digest,
    sign_digest,
)
from agentrail_shared.evm import (
    Receipt,
    abi_decode,
    abi_encode,
    hex_to_bytes,
    recover_digest,
    selector,
    to_hex,
)
from agentrail_shared.userop import GasEstimate, OpReceipt, UserOp, user_op_hash

pytestmark = pytest.mark.anyio

CHAIN = 31337
NOW = 1_800_000_000
ACCOUNT = "0x00000000000000000000000000000000000ACC01"
VALIDATOR = "0x0000000000000000000000000000000000000Fa1"
MARKET = "0x00000000000000000000000000000000000AA7E1"
USDC = "0x0000000000000000000000000000000000005dc0"
PROVIDER = "0x000000000000000000000000000000000000B0B0"
WORKER_KEY = bytes.fromhex("77" * 32)
SESSION_KEY = bytes.fromhex("0a" * 32)
MODEL = "agentrail/reference-mlp@1"
PRICE = 250_000
DATA = b"classify this"
OUTPUT = b'{"model":"agentrail/reference-mlp@1","scores":["0.2500","0.2500","0.2500","0.2500"]}'
URL = "http://worker.test"


def mandate(**over: Any) -> ComputeMandate:
    base: dict[str, Any] = {
        "chain_id": CHAIN,
        "account": ACCOUNT,
        "signer": SessionSigner(SESSION_KEY).address,
        "validator": VALIDATOR,
        "marketplace": MARKET,
        "asset": USDC,
        "providers": {"ref": {"url": URL, "address": PROVIDER}},
        "models": [MODEL],
        "max_price_per_job": 1_000_000,
        "daily_limit": 2_000_000,
        "max_jobs_per_day": 4,
        "expires_at": NOW + 86_400,
    }
    return ComputeMandate.model_validate(base | over)


SESSION = SessionView(USDC, 5_000_000, 50_000_000, 20, True, True, True)


@pytest.mark.parametrize(
    ("session", "m", "msg"),
    [
        (replace(SESSION, active=False), mandate(), "not active"),
        (replace(SESSION, token=MARKET), mandate(), "token"),
        (replace(SESSION, max_per_tx=999_999), mandate(), "maxPerTx"),
        (replace(SESSION, daily_limit=1), mandate(), "dailyLimit"),
        (replace(SESSION, max_tx_per_day=3), mandate(), "maxTxPerDay"),
        (replace(SESSION, recipient_ok=False), mandate(), "pay the marketplace"),
        (replace(SESSION, call_ok=False), mandate(), "createJob"),
        (SESSION, mandate(chain_id=84532), "chain"),
    ],
)
def test_mandate_must_be_stricter_than_the_session(session: SessionView, m: ComputeMandate, msg: str) -> None:
    with pytest.raises(ComputeStartupError, match=msg):
        check_mandate_against_session(m, session, m.chain_id if msg != "chain" else CHAIN, m.signer)


def test_signer_must_match() -> None:
    m = mandate()
    check_mandate_against_session(m, SESSION, CHAIN, m.signer)
    with pytest.raises(ComputeStartupError, match="signer"):
        check_mandate_against_session(m, SESSION, CHAIN, PROVIDER)


def test_mandate_is_testnet_only() -> None:
    with pytest.raises(ValueError, match="31337"):
        mandate(chain_id=1)


# ------------------------------------------------------------------ fakes


class FakeRpc:
    """Answers the views the buyer reads; jobs submitted by the 'worker' are visible here."""

    def __init__(self) -> None:
        self.output_hash = output_hash(OUTPUT)
        self.job_status = 2  # Submitted
        self.provider_active = True
        self.logs: tuple[Mapping[str, Any], ...] = ()

    async def latest_block(self) -> Mapping[str, Any]:
        return {"timestamp": hex(NOW), "baseFeePerGas": hex(1_000_000_000)}

    async def max_priority_fee(self) -> int:
        return 1_000_000

    async def chain_id(self) -> int:
        return CHAIN

    async def call(self, to: str, data: bytes, **_: Any) -> bytes:
        sel = data[:4]
        if sel == selector("providerOf(address)"):
            signer = recover_signer()
            return abi_encode(
                ["(address,bool,uint48,uint64,uint64,uint128,uint128,uint128)"],
                [(signer, self.provider_active, 0, 0, 0, 100_000_000, 0, 0)],
            )
        if sel == selector("getNonce(address,uint192)"):
            return abi_encode(["uint256"], [5])
        if sel == selector("jobOf(uint256)"):
            return abi_encode(
                ["(address,address,bytes32,bytes32,bytes32,uint128,uint128,uint128,uint48,uint48,uint8)"],
                [
                    (
                        ACCOUNT,
                        PROVIDER,
                        model_id(MODEL),
                        input_hash(DATA),
                        self.output_hash,
                        PRICE,
                        0,
                        0,
                        NOW + 900,
                        NOW + 1200,
                        self.job_status,
                    )
                ],
            )
        raise AssertionError(f"unexpected call {to_hex(sel)}")

    async def receipt(self, tx_hash: str) -> Receipt:
        return Receipt(tx_hash, 1, 10, 300_000, self.logs)


def recover_signer() -> str:
    from eth_account import Account  # noqa: PLC0415

    return str(Account.from_key(WORKER_KEY).address)


class FakeBundler:
    def __init__(self, rpc: FakeRpc, *, succeed: bool = True) -> None:
        self.rpc = rpc
        self.succeed = succeed
        self.sent: list[UserOp] = []

    async def estimate(self, op: UserOp) -> GasEstimate:
        return GasEstimate(60_000, 150_000, 250_000)

    async def send(self, op: UserOp) -> bytes:
        self.sent.append(op)
        h = user_op_hash(op, CHAIN)
        self.rpc.logs = (
            {
                "address": MARKET,
                "topics": [
                    to_hex(JOB_CREATED_TOPIC),
                    to_hex((42).to_bytes(32, "big")),
                    "0x" + "00" * 12 + ACCOUNT[2:],
                ],
                "data": "0x",
            },
        )
        return h

    async def wait(self, op_hash: bytes, **_: Any) -> OpReceipt:
        return OpReceipt(self.succeed, "0x" + "ab" * 32, None if self.succeed else "AA reverted")


def quote(**over: Any) -> SignedQuote:
    q = Quote(
        provider=PROVIDER,
        buyer=ACCOUNT,
        model_id=to_hex(model_id(MODEL)),
        input_hash=to_hex(input_hash(DATA)),
        price=PRICE,
        deadline=NOW + 900,
        expiry=NOW + 120,
        nonce=7,
    ).model_copy(update=over)
    return SignedQuote(quote=q, signature=to_hex(sign_digest(WORKER_KEY, quote_digest(q, CHAIN, MARKET))))


def worker_app(sq: SignedQuote, *, output: bytes = OUTPUT, state: str = "submitted") -> httpx.MockTransport:
    def handle(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/quotes":
            return httpx.Response(200, json=sq.model_dump(by_alias=True))
        if req.url.path == "/v1/jobs":
            return httpx.Response(202, json={"jobId": 42, "state": "queued"})
        if req.url.path == "/v1/jobs/42":
            return httpx.Response(
                200, json={"state": state, "output": base64.b64encode(output).decode(), "receiptTx": "0x01"}
            )
        return httpx.Response(404)

    return httpx.MockTransport(handle)


def buyer(
    sq: SignedQuote | None = None, *, m: ComputeMandate | None = None, succeed: bool = True, **app: Any
) -> tuple[ComputeBuyer, FakeRpc, FakeBundler]:
    rpc = FakeRpc()
    bundler = FakeBundler(rpc, succeed=succeed)
    b = ComputeBuyer(
        m or mandate(),
        SessionSigner(SESSION_KEY),
        rpc,  # type: ignore[arg-type]
        bundler,  # type: ignore[arg-type]
        SpendLedger(),
        http=httpx.AsyncClient(transport=worker_app(sq or quote(), **app)),
        result_timeout_s=1.0,
        poll_s=0.01,
    )
    return b, rpc, bundler


# ------------------------------------------------------------------ the purchase


async def test_buys_with_one_batched_session_op_and_verifies_output() -> None:
    b, _, bundler = buyer()
    r = await b.buy("ref", MODEL, DATA)
    assert r.job_id == 42
    assert r.output == OUTPUT
    assert r.price == PRICE
    assert len(bundler.sent) == 1
    op = bundler.sent[0]
    assert op.nonce == 5
    # session signature: validator || signer || EIP-191(userOpHash)
    assert op.signature[:20] == hex_to_bytes(VALIDATOR)
    assert (
        recover_digest(_eip191(user_op_hash(op, CHAIN)), op.signature[40:])
        == SessionSigner(SESSION_KEY).address
    )
    # executeUserOp || execute(batch, [transfer(marketplace, price), createJob(quote, sig)])
    mode, execution = abi_decode(["bytes32", "bytes"], op.call_data[8:])
    assert mode[0] == 1
    (calls,) = abi_decode(["(address,uint256,bytes)[]"], execution)
    assert [c[0].lower() for c in calls] == [USDC.lower(), MARKET.lower()]
    to, amount = abi_decode(["address", "uint256"], calls[0][2][4:])
    assert to.lower() == MARKET.lower()
    assert amount == PRICE
    assert calls[1][2][:4] == CREATE_JOB_SELECTOR
    (q, _sig) = abi_decode([QUOTE_TUPLE, "bytes"], calls[1][2][4:])
    assert q[4] == PRICE
    assert b.ledger.window(NOW) == (PRICE, 1)


def _eip191(h: bytes) -> bytes:
    from agentrail_shared.evm import keccak  # noqa: PLC0415

    return keccak(b"\x19Ethereum Signed Message:\n32" + h)


@pytest.mark.parametrize(
    ("sq", "detail"),
    [
        (quote(price=1_000_001), "max_price_per_job"),
        (quote(buyer=PROVIDER), "another buyer"),
        (quote(provider=ACCOUNT), "another provider"),
        (quote(model_id=to_hex(model_id("other@1"))), "another model"),
        (quote(input_hash=to_hex(input_hash(b"other"))), "other input"),
        (quote(expiry=NOW), "expired"),
        (quote(deadline=NOW + 3601), "deadline"),
        (quote(deadline=NOW), "deadline"),
    ],
)
async def test_bad_quotes_are_refused_before_any_op(sq: SignedQuote, detail: str) -> None:
    b, _, bundler = buyer(sq)
    with pytest.raises(ComputeRefusedError, match=detail):
        await b.buy("ref", MODEL, DATA)
    assert bundler.sent == []
    assert b.ledger.window(NOW) == (0, 0)


async def test_quote_signed_by_another_key_is_refused() -> None:
    q = quote().quote
    forged = SignedQuote(
        quote=q, signature=to_hex(sign_digest(bytes.fromhex("66" * 32), quote_digest(q, CHAIN, MARKET)))
    )
    b, _, bundler = buyer(forged)
    with pytest.raises(ComputeRefusedError, match="on-chain signer"):
        await b.buy("ref", MODEL, DATA)
    assert bundler.sent == []


async def test_inactive_provider_is_refused() -> None:
    b, rpc, bundler = buyer()
    rpc.provider_active = False
    with pytest.raises(ComputeRefusedError, match="inactive"):
        await b.buy("ref", MODEL, DATA)
    assert bundler.sent == []


@pytest.mark.parametrize(
    ("provider", "model", "data", "reason"),
    [
        ("nobody", MODEL, DATA, "unknown_provider"),
        ("ref", "other@1", DATA, "model_not_allowed"),
        ("ref", MODEL, b"", "bad_input"),
    ],
)
async def test_mandate_refusals(provider: str, model: str, data: bytes, reason: str) -> None:
    b, _, bundler = buyer()
    with pytest.raises(ComputeRefusedError) as e:
        await b.buy(provider, model, data)
    assert e.value.reason == reason
    assert bundler.sent == []


async def test_expired_mandate() -> None:
    b, _, _ = buyer(m=mandate(expires_at=NOW))
    with pytest.raises(ComputeRefusedError, match="mandate_expired"):
        await b.buy("ref", MODEL, DATA)


async def test_daily_limit_and_count() -> None:
    b, _, bundler = buyer(m=mandate(daily_limit=PRICE * 2, max_jobs_per_day=3))
    await b.buy("ref", MODEL, DATA)
    await b.buy("ref", MODEL, DATA)
    with pytest.raises(ComputeRefusedError, match="daily_limit"):
        await b.buy("ref", MODEL, DATA)
    b2, _, _ = buyer(m=mandate(max_jobs_per_day=1))
    await b2.buy("ref", MODEL, DATA)
    with pytest.raises(ComputeRefusedError, match="daily_count"):
        await b2.buy("ref", MODEL, DATA)
    assert len(bundler.sent) == 2


async def test_output_not_matching_the_receipt_is_refused() -> None:
    b, _, _ = buyer(output=OUTPUT + b" ")
    with pytest.raises(ComputeRefusedError, match="output_mismatch"):
        await b.buy("ref", MODEL, DATA)


async def test_no_receipt_on_chain_is_refused() -> None:
    b, rpc, _ = buyer()
    rpc.job_status = 1  # Created: the worker claims a result the chain does not have
    with pytest.raises(ComputeRefusedError, match="unverified_result"):
        await b.buy("ref", MODEL, DATA)


async def test_failed_job_and_reverted_op() -> None:
    b, _, _ = buyer(state="failed")
    with pytest.raises(ComputeRefusedError, match="job_failed"):
        await b.buy("ref", MODEL, DATA)
    b2, _, _ = buyer(succeed=False)
    with pytest.raises(ComputeRefusedError, match="create_job_reverted"):
        await b2.buy("ref", MODEL, DATA)
    assert b2.ledger.window(NOW) == (0, 0)  # a reverted batch moved nothing
