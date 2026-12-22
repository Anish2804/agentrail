"""Marketplace digests and calldata agree with the contract (vectors from ComputeVectors.t.sol)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from eth_account import Account
from pydantic import ValidationError

from agentrail_shared.compute import (
    QUOTE_TUPLE,
    MarketplaceReader,
    Quote,
    SignedQuote,
    Status,
    attestation_digest,
    bytes32_hex,
    claim_data,
    create_job_data,
    finalize_data,
    model_id,
    quote_digest,
    quote_signer,
    receipt_digest,
    reclaim_data,
    sign_digest,
    submit_receipt_data,
    transfer_data,
)
from agentrail_shared.evm import (
    abi_decode,
    abi_encode,
    hex_to_bytes,
    keccak,
    recover_digest,
    selector,
    to_hex,
)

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


def test_attestation_digest_matches_contract() -> None:
    d = attestation_digest(
        V["jobId"],
        hex_to_bytes(V["outputHash"]),
        hex_to_bytes(V["attestedOutputHash"]),
        chain_id=V["chainId"],
        marketplace=V["marketplace"],
    )
    assert to_hex(d) == V["attestationDigest"]
    assert (recover_digest(d, hex_to_bytes(V["attestationSignature"])) or "").lower() == V["verifier"].lower()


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


def test_settlement_calldata() -> None:
    assert finalize_data(7)[:4] == selector("finalize(uint256)")
    assert abi_decode(["uint256"], reclaim_data(9)[4:]) == (9,)
    assert claim_data() == selector("claim()")
    jid, out_h, sig = abi_decode(
        ["uint256", "bytes32", "bytes"], submit_receipt_data(3, b"\x05" * 32, b"\x01" * 65)[4:]
    )
    assert (jid, out_h, sig) == (3, b"\x05" * 32, b"\x01" * 65)
    to, amount = abi_decode(["address", "uint256"], transfer_data(V["marketplace"], 5)[4:])
    assert to.lower() == V["marketplace"].lower()
    assert amount == 5
    assert model_id("agentrail/reference-mlp@1") == keccak(b"agentrail/reference-mlp@1")
    assert bytes32_hex(b"\xab" * 32) == "0x" + "ab" * 32


class _Rpc:
    """Answers the marketplace views like the contract's ABI encodes them."""

    async def call(self, to: str, data: bytes, **_: Any) -> bytes:
        sel = data[:4]
        if sel == selector("jobOf(uint256)"):
            job = (V["buyer"], V["provider"], b"\x01" * 32, b"\x02" * 32, b"\x03" * 32, 5, 6, 7, 8, 9, 2)
            return abi_encode([_JOB], [job])
        if sel == selector("providerOf(address)"):
            return abi_encode([_PROV], [(V["signer"], True, 1, 2, 3, 4, 5, 6)])
        if sel == selector("params()"):
            return abi_encode(["(uint32,uint32,uint16,uint16,uint128)"], [(7200, 300, 100, 15000, 10)])
        if sel == selector("claimable(address)"):
            return abi_encode(["uint256"], [42])
        if sel == selector("token()"):
            return abi_encode(["address"], [V["buyer"]])
        raise AssertionError("unexpected call")


_JOB = "(address,address,bytes32,bytes32,bytes32,uint128,uint128,uint128,uint48,uint48,uint8)"
_PROV = "(address,bool,uint48,uint64,uint64,uint128,uint128,uint128)"


@pytest.mark.anyio
async def test_marketplace_reader_decodes_views() -> None:
    r = MarketplaceReader(_Rpc(), V["marketplace"])  # type: ignore[arg-type]
    job = await r.job(1)
    assert job.status is Status.SUBMITTED
    assert job.output_hash == b"\x03" * 32
    assert job.finalize_after == 9
    p = await r.provider(V["provider"])
    assert p.active
    assert p.stake == 4
    assert (await r.params()).challenge_window == 300
    assert await r.claimable(V["buyer"]) == 42
    assert (await r.token()).lower() == V["buyer"].lower()


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
