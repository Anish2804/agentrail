"""Marketplace digests and calldata agree with the contract (vectors from ComputeVectors.t.sol)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from eth_account import Account
from pydantic import ValidationError

from agentrail_shared.compute import (
    QUOTE_TUPLE,
    Quote,
    SignedQuote,
    create_job_data,
    quote_digest,
    quote_signer,
    receipt_digest,
    sign_digest,
)
from agentrail_shared.evm import abi_decode, hex_to_bytes, recover_digest, selector, to_hex

V = json.loads(
    (Path(__file__).resolve().parents[3] / "packages/contracts/test/vectors/compute_vectors.json").read_text()
)
QUOTE = Quote(
    provider=V["provider"],
    buyer=V["buyer"],
    model_id=V["modelId"],
    input_hash=V["inputHash"],
    price=V["price"],
    deadline=V["deadline"],
    expiry=V["expiry"],
    nonce=V["nonce"],
)


def test_quote_digest_matches_contract() -> None:
    assert to_hex(quote_digest(QUOTE, V["chainId"], V["marketplace"])) == V["quoteDigest"]


def test_receipt_digest_matches_contract() -> None:
    d = receipt_digest(
        V["jobId"],
        hex_to_bytes(V["modelId"]),
        hex_to_bytes(V["inputHash"]),
        hex_to_bytes(V["outputHash"]),
        chain_id=V["chainId"],
        marketplace=V["marketplace"],
    )
    assert to_hex(d) == V["receiptDigest"]


def test_contract_signature_recovers_to_worker() -> None:
    sq = SignedQuote(quote=QUOTE, signature=V["quoteSignature"])
    assert (quote_signer(sq, V["chainId"], V["marketplace"]) or "").lower() == V["signer"].lower()
    bumped = QUOTE.model_copy(update={"price": QUOTE.price + 1})
    tampered = SignedQuote(quote=bumped, signature=V["quoteSignature"])
    assert (quote_signer(tampered, V["chainId"], V["marketplace"]) or "").lower() != V["signer"].lower()


def test_sign_digest_round_trip() -> None:
    key = bytes.fromhex("11" * 32)
    d = quote_digest(QUOTE, 31337, V["marketplace"])
    sig = sign_digest(key, d)
    assert len(sig) == 65
    assert (recover_digest(d, sig) or "").lower() == Account.from_key(key).address.lower()


def test_create_job_calldata() -> None:
    sq = SignedQuote(quote=QUOTE, signature=V["quoteSignature"])
    data = create_job_data(sq)
    assert data[:4] == selector(f"createJob({QUOTE_TUPLE},bytes)")
    (q, sig) = abi_decode([QUOTE_TUPLE, "bytes"], data[4:])
    assert q[4] == V["price"]
    assert to_hex(sig) == V["quoteSignature"]


def test_quote_validation() -> None:
    with pytest.raises(ValidationError):
        Quote.model_validate({**QUOTE.model_dump(by_alias=True), "price": 0})
    with pytest.raises(ValidationError):
        Quote.model_validate({**QUOTE.model_dump(by_alias=True), "modelId": "0x12"})
    with pytest.raises(ValidationError):
        Quote.model_validate({**QUOTE.model_dump(by_alias=True), "extra": 1})
