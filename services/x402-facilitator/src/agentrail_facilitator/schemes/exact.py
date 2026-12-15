"""x402 `exact` scheme on EVM (specs/schemes/exact/scheme_exact_evm.md @ 0e6e8c55): verification and the
settlement transaction for the `eip3009` (default) and `permit2` asset transfer methods. ERC-7710 is not
supported.

Verification is read-only. Its result carries a `SettlementPlan`: the exact call /settle will broadcast, and
the payment's on-chain replay identity (`payment_id`), which is what the settlement store locks on.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Final, Literal

from pydantic import ValidationError

from agentrail_facilitator.chain import Chain
from agentrail_facilitator.config import PERMIT2, X402_EXACT_PERMIT2_PROXY, Asset, Settings
from agentrail_shared import eip712
from agentrail_shared.evm import (
    abi_encode,
    encode_call,
    hex_to_bytes,
    keccak,
    recover_digest,
    same_address,
    to_hex,
)
from agentrail_shared.x402 import errors
from agentrail_shared.x402.models import (
    ExactEip3009Payload,
    ExactPermit2Payload,
    FacilitatorRequest,
    PaymentRequirements,
)

Method = Literal["eip3009", "permit2"]
_ID_TAG: Final = keccak(b"agentrail.x402.payment.v1")
_TWA_BYTES: Final = "transferWithAuthorization(address,address,uint256,uint256,uint256,bytes32,bytes)"
_PROXY_SETTLE: Final = "settle(((address,uint256),uint256,uint256),address,(address,uint256),bytes)"


@dataclass(frozen=True)
class SettlementPlan:
    payment_id: str
    payload_hash: str
    method: Method
    payer: str
    asset: str
    pay_to: str
    amount: int
    nonce: str
    valid_before: int
    to: str
    data: bytes


@dataclass(frozen=True)
class Verdict:
    valid: bool
    reason: str | None = None
    payer: str | None = None
    plan: SettlementPlan | None = None


def _bad(reason: str, payer: str | None = None) -> Verdict:
    return Verdict(False, reason, payer)


def payload_hash(req: FacilitatorRequest) -> str:
    """Identity of what the client signed (scheme payload + chosen requirements), for idempotent settle."""
    body = {"payload": req.payment_payload.payload, "accepted": req.payment_payload.accepted.wire()}
    return "0x" + hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def payment_id(chain_id: int, registry: str, payer: str, nonce: bytes) -> str:
    """Replay identity: the (token or Permit2, payer, nonce) triple the chain itself refuses to use twice."""
    return to_hex(
        keccak(
            abi_encode(
                ["bytes32", "uint256", "address", "address", "bytes32"],
                [_ID_TAG, chain_id, registry, payer, nonce],
            )
        )
    )


def transfer_method(r: PaymentRequirements) -> str:
    return r.extra_str("assetTransferMethod") or "eip3009"


def _same_requirements(a: PaymentRequirements, b: PaymentRequirements) -> bool:
    return (
        a.scheme == b.scheme
        and a.network == b.network
        and a.amount == b.amount
        and same_address(a.asset, b.asset)
        and same_address(a.pay_to, b.pay_to)
        and a.max_timeout_seconds == b.max_timeout_seconds
        and transfer_method(a) == transfer_method(b)
    )


def _simulation_reason(reason: str) -> str:
    r = reason.lower()
    if "signature" in r:
        return errors.SIGNATURE
    if "already used" in r or "authorization is used" in r or "nonce" in r:
        return errors.NONCE_USED
    if "balance" in r:
        return errors.INSUFFICIENT_FUNDS
    if "not yet valid" in r:
        return errors.VALID_AFTER
    if "expired" in r:
        return errors.VALID_BEFORE
    return errors.SIMULATION_FAILED


async def verify(settings: Settings, chain: Chain, req: FacilitatorRequest) -> Verdict:
    r, p = req.payment_requirements, req.payment_payload
    if req.x402_version != 2 or p.x402_version != 2:  # noqa: PLR2004
        return _bad(errors.INVALID_VERSION)
    if r.scheme != "exact" or p.accepted.scheme != "exact":
        return _bad(errors.UNSUPPORTED_SCHEME)
    if r.network != settings.network:
        return _bad(errors.INVALID_NETWORK)
    asset = settings.asset(r.asset)
    if asset is None:
        return _bad(errors.INVALID_REQUIREMENTS)
    flow = r.extra_str("paymentFlow")
    if flow not in (None, "authorization"):
        return _bad(errors.INVALID_REQUIREMENTS)
    if not _same_requirements(r, p.accepted):
        return _bad(errors.REQUIREMENTS_MISMATCH)
    method = transfer_method(r)
    if method == "eip3009":
        return await _verify_eip3009(settings, chain, req, asset)
    if method == "permit2" and settings.permit2_enabled:
        return await _verify_permit2(settings, chain, req, asset)
    return _bad(errors.UNSUPPORTED_SCHEME)


async def _check_window(
    chain: Chain,
    settings: Settings,
    r: PaymentRequirements,
    valid_after: int,
    valid_before: int,
    *,
    strict_after: bool,
) -> str | None:
    now = await chain.now()
    if (now <= valid_after) if strict_after else (now < valid_after):
        return errors.VALID_AFTER
    if valid_before < now + settings.min_validity_s:
        return errors.VALID_BEFORE
    if valid_before > now + r.max_timeout_seconds + settings.clock_skew_s:
        return errors.TIMEOUT_TOO_LONG
    return None


async def _verify_eip3009(settings: Settings, chain: Chain, req: FacilitatorRequest, asset: Asset) -> Verdict:
    r = req.payment_requirements
    try:
        x = ExactEip3009Payload.model_validate(req.payment_payload.payload)
    except ValidationError:
        return _bad(errors.INVALID_PAYLOAD)
    a = x.authorization
    payer = a.from_
    if (r.extra_str("name") or asset.name) != asset.name or (
        r.extra_str("version") or asset.version
    ) != asset.version:
        return _bad(errors.INVALID_REQUIREMENTS, payer)
    if not same_address(a.to, r.pay_to):
        return _bad(errors.RECIPIENT_MISMATCH, payer)
    if int(a.value) != r.amount_int:
        return _bad(errors.VALUE_MISMATCH, payer)
    if same_address(payer, r.pay_to):
        return _bad(errors.INVALID_PAYLOAD, payer)
    # USDC: block.timestamp > validAfter and < validBefore
    if (
        w := await _check_window(
            chain, settings, r, int(a.valid_after), int(a.valid_before), strict_after=True
        )
    ) is not None:
        return _bad(w, payer)
    nonce = hex_to_bytes(a.nonce)
    if await chain.authorization_state(asset.address, payer, nonce):
        return _bad(errors.NONCE_USED, payer)
    if await chain.token_balance(asset.address, payer) < int(a.value):
        return _bad(errors.INSUFFICIENT_FUNDS, payer)
    sig = hex_to_bytes(x.signature)
    if not await chain.has_code(payer):
        digest = eip712.transfer_with_authorization_hash(
            domain_sep=eip712.domain_separator(asset.name, asset.version, chain.chain_id, asset.address),
            from_=payer,
            to=a.to,
            value=int(a.value),
            valid_after=int(a.valid_after),
            valid_before=int(a.valid_before),
            nonce=nonce,
        )
        if not same_address(recover_digest(digest, sig) or "", payer):
            return _bad(errors.SIGNATURE, payer)
    data = encode_call(
        _TWA_BYTES,
        ["address", "address", "uint256", "uint256", "uint256", "bytes32", "bytes"],
        [payer, a.to, int(a.value), int(a.valid_after), int(a.valid_before), nonce, sig],
    )
    sim = await chain.simulate(asset.address, data)
    if not sim.ok:
        return _bad(_simulation_reason(sim.reason), payer)
    plan = SettlementPlan(
        payment_id=payment_id(chain.chain_id, asset.address, payer, nonce),
        payload_hash=payload_hash(req),
        method="eip3009",
        payer=payer,
        asset=asset.address,
        pay_to=a.to,
        amount=int(a.value),
        nonce=a.nonce,
        valid_before=int(a.valid_before),
        to=asset.address,
        data=data,
    )
    return Verdict(True, None, payer, plan)


async def _verify_permit2(settings: Settings, chain: Chain, req: FacilitatorRequest, asset: Asset) -> Verdict:
    r = req.payment_requirements
    try:
        x = ExactPermit2Payload.model_validate(req.payment_payload.payload)
    except ValidationError:
        return _bad(errors.INVALID_PAYLOAD)
    a = x.permit2_authorization
    payer = a.from_
    if not same_address(a.spender, X402_EXACT_PERMIT2_PROXY):
        return _bad(errors.INVALID_PAYLOAD, payer)
    if not same_address(a.permitted.token, asset.address):
        return _bad(errors.ASSET_MISMATCH, payer)
    if not same_address(a.witness.to, r.pay_to):
        return _bad(errors.RECIPIENT_MISMATCH, payer)
    amount = int(a.permitted.amount)
    if amount != r.amount_int:
        return _bad(errors.VALUE_MISMATCH, payer)
    if same_address(payer, r.pay_to):
        return _bad(errors.INVALID_PAYLOAD, payer)
    deadline, valid_after = int(a.deadline), int(a.witness.valid_after)
    if (w := await _check_window(chain, settings, r, valid_after, deadline, strict_after=False)) is not None:
        return _bad(w, payer)
    nonce = int(a.nonce)
    if await chain.permit2_nonce_used(payer, nonce):
        return _bad(errors.NONCE_USED, payer)
    if await chain.permit2_allowance(asset.address, payer) < amount:
        return _bad(errors.PERMIT2_ALLOWANCE, payer)
    if await chain.token_balance(asset.address, payer) < amount:
        return _bad(errors.INSUFFICIENT_FUNDS, payer)
    sig = hex_to_bytes(x.signature)
    if not await chain.has_code(payer):
        digest = eip712.permit2_witness_hash(
            chain_id=chain.chain_id,
            permit2=PERMIT2,
            token=asset.address,
            amount=amount,
            spender=X402_EXACT_PERMIT2_PROXY,
            nonce=nonce,
            deadline=deadline,
            to=a.witness.to,
            valid_after=valid_after,
        )
        if not same_address(recover_digest(digest, sig) or "", payer):
            return _bad(errors.SIGNATURE, payer)
    data = encode_call(
        _PROXY_SETTLE,
        ["((address,uint256),uint256,uint256)", "address", "(address,uint256)", "bytes"],
        [((asset.address, amount), nonce, deadline), payer, (a.witness.to, valid_after), sig],
    )
    sim = await chain.simulate(X402_EXACT_PERMIT2_PROXY, data)
    if not sim.ok:
        return _bad(_simulation_reason(sim.reason), payer)
    plan = SettlementPlan(
        payment_id=payment_id(chain.chain_id, PERMIT2, payer, nonce.to_bytes(32)),
        payload_hash=payload_hash(req),
        method="permit2",
        payer=payer,
        asset=asset.address,
        pay_to=a.witness.to,
        amount=amount,
        nonce=str(nonce),
        valid_before=deadline,
        to=X402_EXACT_PERMIT2_PROXY,
        data=data,
    )
    return Verdict(True, None, payer, plan)


@dataclass(frozen=True)
class Identity:
    payment_id: str
    payload_hash: str
    method: Method


def identify(settings: Settings, req: FacilitatorRequest) -> Identity | None:
    """The payment's replay identity from the payload alone (no chain reads); None if it cannot be parsed."""
    asset = settings.asset(req.payment_requirements.asset)
    if asset is None:
        return None
    method = transfer_method(req.payment_requirements)
    try:
        if method == "eip3009":
            a = ExactEip3009Payload.model_validate(req.payment_payload.payload).authorization
            pid = payment_id(settings.chain_id, asset.address, a.from_, hex_to_bytes(a.nonce))
            return Identity(pid, payload_hash(req), "eip3009")
        if method == "permit2":
            p = ExactPermit2Payload.model_validate(req.payment_payload.payload).permit2_authorization
            pid = payment_id(settings.chain_id, PERMIT2, p.from_, int(p.nonce).to_bytes(32))
            return Identity(pid, payload_hash(req), "permit2")
    except ValidationError:
        return None
    return None
