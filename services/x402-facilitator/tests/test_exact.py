"""Verification of the exact EVM scheme against a fake chain: every rejection reason and the happy paths."""

from __future__ import annotations

import secrets
from typing import Any

import pytest
from eth_account import Account

from agentrail_facilitator.chain import Simulation, decode_revert
from agentrail_facilitator.config import PERMIT2, X402_EXACT_PERMIT2_PROXY
from agentrail_facilitator.schemes import exact
from agentrail_shared import eip712
from agentrail_shared.evm import abi_encode, hex_to_bytes, keccak
from agentrail_shared.x402 import errors
from agentrail_shared.x402.models import FacilitatorRequest

from .conftest import ASSET, CHAIN, NOW, PAY_TO, FakeChain, Payer, eip3009_request, new_payer, settings

pytestmark = pytest.mark.anyio


def funded(p: Payer, amount: int = 10**9) -> FakeChain:
    return FakeChain(balances={p.address.lower(): amount})


def mutate(req: FacilitatorRequest, **changes: Any) -> FacilitatorRequest:
    """Rebuild the request with top-level, requirements or accepted changes (wire names)."""
    w = req.wire()
    for k, v in changes.items():
        if k.startswith("req."):
            w["paymentRequirements"][k[4:]] = v
        elif k.startswith("acc."):
            w["paymentPayload"]["accepted"][k[4:]] = v
        elif k.startswith("auth."):
            w["paymentPayload"]["payload"]["authorization"][k[5:]] = v
        elif k == "payload":
            w["paymentPayload"]["payload"] = v
        else:
            w[k] = v
    return FacilitatorRequest.model_validate(w)


async def test_valid_eoa_payment_builds_settlement_plan() -> None:
    p = new_payer()
    req = eip3009_request(p)
    v = await exact.verify(settings(), funded(p), req)
    assert v.valid, v.reason
    assert v.plan is not None
    assert v.plan.payer == p.address
    assert v.plan.to == ASSET
    assert v.plan.data[:4] == bytes.fromhex("cf092995")  # transferWithAuthorization(...,bytes)
    ident = exact.identify(settings(), req)
    assert ident is not None
    assert ident.payment_id == v.plan.payment_id
    assert ident.payload_hash == v.plan.payload_hash


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"x402Version": 1}, errors.INVALID_VERSION),
        ({"req.scheme": "upto", "acc.scheme": "upto"}, errors.UNSUPPORTED_SCHEME),
        ({"req.network": "eip155:84532", "acc.network": "eip155:84532"}, errors.INVALID_NETWORK),
        ({"req.asset": PAY_TO, "acc.asset": PAY_TO}, errors.INVALID_REQUIREMENTS),
        ({"req.amount": "20000"}, errors.REQUIREMENTS_MISMATCH),
        ({"acc.payTo": ASSET}, errors.REQUIREMENTS_MISMATCH),
        (
            {"req.extra": {"paymentFlow": "upfront"}, "acc.extra": {"paymentFlow": "upfront"}},
            errors.INVALID_REQUIREMENTS,
        ),
        ({"req.extra": {"name": "USD Coin"}, "acc.extra": {"name": "USD Coin"}}, errors.INVALID_REQUIREMENTS),
        (
            {
                "req.extra": {"assetTransferMethod": "erc7710"},
                "acc.extra": {"assetTransferMethod": "erc7710"},
            },
            errors.UNSUPPORTED_SCHEME,
        ),
        ({"payload": {"signature": "0x00"}}, errors.INVALID_PAYLOAD),
    ],
)
async def test_request_level_rejections(change: dict[str, Any], reason: str) -> None:
    p = new_payer()
    v = await exact.verify(settings(), funded(p), mutate(eip3009_request(p), **change))
    assert (v.valid, v.reason) == (False, reason)


async def test_authorization_rejections() -> None:
    p = new_payer()
    s, chain = settings(), funded(p)
    cases: list[tuple[FacilitatorRequest, str]] = [
        (eip3009_request(p, to=ASSET), errors.RECIPIENT_MISMATCH),
        (eip3009_request(p, value=9_999, amount=10_000), errors.VALUE_MISMATCH),
        (eip3009_request(p, valid_after=NOW), errors.VALID_AFTER),  # USDC needs now > validAfter
        (eip3009_request(p, valid_before=NOW + 5), errors.VALID_BEFORE),  # under min_validity_s (6)
        (eip3009_request(p, valid_before=NOW + 60 + 31), errors.TIMEOUT_TOO_LONG),
        (eip3009_request(p, sign_value=1), errors.SIGNATURE),  # signed a different value
    ]
    for req, reason in cases:
        v = await exact.verify(s, chain, req)
        assert (v.valid, v.reason, v.payer) == (False, reason, p.address), reason
    # payer == payTo
    self_pay = mutate(
        eip3009_request(p), **{"req.payTo": p.address, "acc.payTo": p.address, "auth.to": p.address}
    )
    assert (await exact.verify(s, chain, self_pay)).reason == errors.INVALID_PAYLOAD


async def test_chain_state_rejections() -> None:
    p = new_payer()
    req = eip3009_request(p)
    nonce = req.payment_payload.payload["authorization"]["nonce"]
    assert (await exact.verify(settings(), FakeChain(), req)).reason == errors.INSUFFICIENT_FUNDS
    used = funded(p)
    used.used.add((p.address.lower(), nonce))
    assert (await exact.verify(settings(), used, req)).reason == errors.NONCE_USED
    for sim_reason, reason in [
        ("invalid signature", errors.SIGNATURE),
        ("FiatTokenV2: authorization is used or canceled", errors.NONCE_USED),
        ("ERC20: transfer amount exceeds balance", errors.INSUFFICIENT_FUNDS),
        ("authorization not yet valid", errors.VALID_AFTER),
        ("authorization expired", errors.VALID_BEFORE),
        ("something else", errors.SIMULATION_FAILED),
    ]:
        chain = funded(p)
        chain.sim = Simulation(False, sim_reason)
        assert (await exact.verify(settings(), chain, req)).reason == reason


async def test_smart_account_payer_is_judged_by_simulation_only() -> None:
    """ERC-1271 payers (AgentRail accounts): no ecrecover; the token's own check (simulated) decides."""
    p = new_payer()
    req = eip3009_request(p, sign_value=1)  # not a valid EOA signature
    chain = funded(p)
    chain.code.add(p.address.lower())
    assert (await exact.verify(settings(), chain, req)).valid
    chain.sim = Simulation(False, "invalid signature")
    assert (await exact.verify(settings(), chain, req)).reason == errors.SIGNATURE


def test_identify_unparseable_or_unknown_asset() -> None:
    p = new_payer()
    req = eip3009_request(p)
    assert exact.identify(settings(), mutate(req, payload={"signature": "0x00"})) is None
    assert exact.identify(settings(), mutate(req, **{"req.asset": PAY_TO})) is None
    assert (
        exact.identify(settings(), mutate(req, **{"req.extra": {"assetTransferMethod": "erc7710"}})) is None
    )


# ------------------------------------------------------------------ permit2


def permit2_request(
    p: Payer,
    *,
    amount: int = 10_000,
    to: str = PAY_TO,
    spender: str = X402_EXACT_PERMIT2_PROXY,
    nonce: int | None = None,
    deadline: int = NOW + 50,
    valid_after: int = NOW - 60,
) -> FacilitatorRequest:
    nonce = nonce if nonce is not None else secrets.randbits(256)
    digest = eip712.permit2_witness_hash(
        chain_id=CHAIN,
        permit2=PERMIT2,
        token=ASSET,
        amount=amount,
        spender=spender,
        nonce=nonce,
        deadline=deadline,
        to=to,
        valid_after=valid_after,
    )

    signed = Account.unsafe_sign_hash(digest, p.key)
    sig = int(signed.r).to_bytes(32) + int(signed.s).to_bytes(32) + bytes([int(signed.v)])
    req_ = {
        "scheme": "exact",
        "network": f"eip155:{CHAIN}",
        "amount": "10000",
        "asset": ASSET,
        "payTo": PAY_TO,
        "maxTimeoutSeconds": 60,
        "extra": {"assetTransferMethod": "permit2", "name": "USDC", "version": "2"},
    }
    payload = {
        "signature": "0x" + sig.hex(),
        "permit2Authorization": {
            "permitted": {"token": ASSET, "amount": str(amount)},
            "from": p.address,
            "spender": spender,
            "nonce": str(nonce),
            "deadline": str(deadline),
            "witness": {"to": to, "validAfter": str(valid_after)},
        },
    }
    return FacilitatorRequest.model_validate(
        {
            "x402Version": 2,
            "paymentPayload": {"x402Version": 2, "accepted": req_, "payload": payload},
            "paymentRequirements": req_,
        }
    )


async def test_permit2_valid_and_rejections() -> None:
    p = new_payer()
    chain = funded(p)
    chain.allowances[p.address.lower()] = 10**9
    req = permit2_request(p, nonce=77)
    v = await exact.verify(settings(), chain, req)
    assert v.valid, v.reason
    assert v.plan is not None
    assert v.plan.to == X402_EXACT_PERMIT2_PROXY
    assert v.plan.nonce == "77"
    ident = exact.identify(settings(), req)
    assert ident is not None
    assert ident.payment_id == v.plan.payment_id

    cases = [
        (permit2_request(p, spender=PAY_TO), errors.INVALID_PAYLOAD),
        (permit2_request(p, to=ASSET), errors.RECIPIENT_MISMATCH),
        (permit2_request(p, amount=1), errors.VALUE_MISMATCH),
        (permit2_request(p, valid_after=NOW + 1), errors.VALID_AFTER),
        (permit2_request(p, deadline=NOW + 1), errors.VALID_BEFORE),
    ]
    for r, reason in cases:
        assert (await exact.verify(settings(), chain, r)).reason == reason
    chain.permit2_used.add((p.address.lower(), 77))
    assert (await exact.verify(settings(), chain, req)).reason == errors.NONCE_USED
    fresh = permit2_request(p)
    chain.allowances[p.address.lower()] = 0
    assert (await exact.verify(settings(), chain, fresh)).reason == errors.PERMIT2_ALLOWANCE
    assert (
        await exact.verify(settings(permit2_enabled=False), chain, fresh)
    ).reason == errors.UNSUPPORTED_SCHEME


def test_decode_revert() -> None:

    assert decode_revert(None) == "reverted without data"
    assert decode_revert(keccak(b"InvalidSignature()")[:4]) == "invalid signature"
    assert (
        decode_revert(keccak(b"Error(string)")[:4] + abi_encode(["string"], ["FiatTokenV2: nope"]))
        == "FiatTokenV2: nope"
    )
    assert decode_revert(keccak(b"Error(string)")[:4] + b"\x01") == "reverted (malformed Error(string))"
    assert decode_revert(hex_to_bytes("0xdeadbeef")) == "reverted (0xdeadbeef)"
