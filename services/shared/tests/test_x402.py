from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest
from eth_account import Account
from eth_account.messages import encode_typed_data

from agentrail_shared import eip712
from agentrail_shared.evm import checksum, encode_call, hex_to_bytes, keccak, recover_digest, selector, to_hex
from agentrail_shared.x402 import errors
from agentrail_shared.x402.codec import HeaderDecodeError, decode_header, encode_header
from agentrail_shared.x402.models import (
    ExactEip3009Payload,
    ExactPermit2Payload,
    FacilitatorRequest,
    PaymentPayload,
    PaymentRequired,
    SettleResponse,
    VerifyResponse,
)
from agentrail_shared.x402.payer import (
    SESSION_1271_SIG_LENGTH,
    Authorization,
    eoa_signature,
    exact_payload,
    parse_session_signature,
    replay_safe_hash,
    session_id,
    session_signature,
    utc_day,
    x402_nonce,
)

VECTORS = Path(__file__).resolve().parents[3] / "packages/contracts/test/vectors/x402_vectors.json"


@pytest.fixture(scope="module")
def v() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(VECTORS.read_text())
    return data


def _auth(v: dict[str, Any]) -> Authorization:
    return Authorization(
        v["account"], v["to"], v["value"], v["validAfter"], v["validBefore"], hex_to_bytes(v["nonce"])
    )


# ------------------------------------------------------------------ contract-generated vectors (ADR-036)


def test_session_nonce_matches_contract(v: dict[str, Any]) -> None:
    sid = session_id(v["signer"], v["sessionNonce"])
    assert to_hex(sid) == v["sessionId"]
    assert to_hex(x402_nonce(v["account"], sid, v["day"], v["slot"])) == v["nonce"]
    assert utc_day(v["validAfter"] + 60) == v["day"]


def test_token_digest_and_replay_safe_hash_match_contract(v: dict[str, Any]) -> None:
    ds = eip712.domain_separator(v["tokenName"], v["tokenVersion"], v["chainId"], v["token"])
    assert to_hex(ds) == v["tokenDomainSeparator"]
    digest = _auth(v).digest(ds)
    assert to_hex(digest) == v["transferDigest"]
    assert to_hex(replay_safe_hash(v["chainId"], v["validator"], v["account"], digest)) == v["replaySafeHash"]


def test_session_signature_is_byte_identical_to_contract_test(v: dict[str, Any]) -> None:
    key = v["signerKey"].to_bytes(32)
    assert Account.from_key(key).address == v["signer"]
    sig = session_signature(
        chain_id=v["chainId"],
        validator=v["validator"],
        session_key=key,
        auth=_auth(v),
        slot=v["slot"],
        token_domain_separator=hex_to_bytes(v["tokenDomainSeparator"]),
    )
    assert to_hex(sig) == v["signature"].lower()
    assert len(sig) == SESSION_1271_SIG_LENGTH
    parts = parse_session_signature(sig)
    assert parts is not None
    assert (parts.validator, parts.signer, parts.slot) == (v["validator"], v["signer"], 3)
    assert parts.authorization == Authorization(
        checksum(v["account"]),
        checksum(v["to"]),
        v["value"],
        v["validAfter"],
        v["validBefore"],
        hex_to_bytes(v["nonce"]),
    )
    assert parse_session_signature(sig[:-1]) is None


# ------------------------------------------------------------------ EIP-712 cross-checked with eth_account


def test_transfer_with_authorization_matches_eth_account_typed_data() -> None:
    token, chain = "0x036CbD53842c5426634e7929541eC2318f3dCF7e", 84532
    auth = Authorization(
        "0x857b06519E91e3A54538791bDbb0E22373e36b66",
        "0x209693Bc6afc0C5328bA36FaF03C514EF312287C",
        10_000,
        1_740_672_089,
        1_740_672_154,
        bytes.fromhex("f3746613c2d920b5fdabc0856f2aeb2d4f88ee6037b8cc5d04a71a4462f13480"),
    )
    ours = auth.digest(eip712.domain_separator("USDC", "2", chain, token))
    typed = encode_typed_data(
        full_message={
            "types": {
                "EIP712Domain": [
                    {"name": "name", "type": "string"},
                    {"name": "version", "type": "string"},
                    {"name": "chainId", "type": "uint256"},
                    {"name": "verifyingContract", "type": "address"},
                ],
                "TransferWithAuthorization": [
                    {"name": "from", "type": "address"},
                    {"name": "to", "type": "address"},
                    {"name": "value", "type": "uint256"},
                    {"name": "validAfter", "type": "uint256"},
                    {"name": "validBefore", "type": "uint256"},
                    {"name": "nonce", "type": "bytes32"},
                ],
            },
            "primaryType": "TransferWithAuthorization",
            "domain": {"name": "USDC", "version": "2", "chainId": chain, "verifyingContract": token},
            "message": {
                "from": auth.from_,
                "to": auth.to,
                "value": auth.value,
                "validAfter": auth.valid_after,
                "validBefore": auth.valid_before,
                "nonce": auth.nonce,
            },
        }
    )
    assert ours == keccak(b"\x19" + typed.version + typed.header + typed.body)


def test_permit2_witness_digest_matches_eth_account_typed_data() -> None:
    permit2, proxy, chain = (
        "0x000000000022D473030F116dDEE9F6B43aC78BA3",
        "0x402085c248EeA27D92E8b30b2C58ed07f9E20001",
        84532,
    )
    token, payee = "0x036CbD53842c5426634e7929541eC2318f3dCF7e", "0x209693Bc6afc0C5328bA36FaF03C514EF312287C"
    nonce = 33247007178036348590600198031289925668252061821958005840077069883511451257277
    ours = eip712.permit2_witness_hash(
        chain_id=chain,
        permit2=permit2,
        token=token,
        amount=10_000,
        spender=proxy,
        nonce=nonce,
        deadline=1_740_672_154,
        to=payee,
        valid_after=1_740_672_089,
    )
    typed = encode_typed_data(
        full_message={
            "types": {
                "EIP712Domain": [
                    {"name": "name", "type": "string"},
                    {"name": "chainId", "type": "uint256"},
                    {"name": "verifyingContract", "type": "address"},
                ],
                "PermitWitnessTransferFrom": [
                    {"name": "permitted", "type": "TokenPermissions"},
                    {"name": "spender", "type": "address"},
                    {"name": "nonce", "type": "uint256"},
                    {"name": "deadline", "type": "uint256"},
                    {"name": "witness", "type": "Witness"},
                ],
                "TokenPermissions": [
                    {"name": "token", "type": "address"},
                    {"name": "amount", "type": "uint256"},
                ],
                "Witness": [{"name": "to", "type": "address"}, {"name": "validAfter", "type": "uint256"}],
            },
            "primaryType": "PermitWitnessTransferFrom",
            "domain": {"name": "Permit2", "chainId": chain, "verifyingContract": permit2},
            "message": {
                "permitted": {"token": token, "amount": 10_000},
                "spender": proxy,
                "nonce": nonce,
                "deadline": 1_740_672_154,
                "witness": {"to": payee, "validAfter": 1_740_672_089},
            },
        }
    )
    assert ours == keccak(b"\x19" + typed.version + typed.header + typed.body)


def test_eoa_signature_recovers_and_high_s_is_rejected() -> None:
    key = (0xB0B).to_bytes(32)
    auth = Authorization(Account.from_key(key).address, "0x" + "22" * 20, 5, 0, 10**10, b"\x01" * 32)
    ds = eip712.domain_separator("USDC", "2", 1, "0x" + "33" * 20)
    sig = eoa_signature(private_key=key, auth=auth, token_domain_separator=ds)
    assert recover_digest(auth.digest(ds), sig) == auth.from_
    n = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
    s_high = (n - int.from_bytes(sig[32:64])).to_bytes(32)
    flipped = sig[:32] + s_high + bytes([55 - sig[64]])
    assert recover_digest(auth.digest(ds), flipped) is None
    assert recover_digest(auth.digest(ds), sig[:64]) is None
    assert recover_digest(b"\x00" * 31, sig) is None
    assert recover_digest(auth.digest(ds), sig[:64] + b"\x05") is None


def test_evm_helpers() -> None:
    assert selector("transfer(address,uint256)") == bytes.fromhex("a9059cbb")
    assert encode_call("balanceOf(address)", ["address"], ["0x" + "11" * 20])[:4] == bytes.fromhex("70a08231")
    with pytest.raises(ValueError, match="not an address"):
        checksum("0x123")
    with pytest.raises(ValueError, match="hex"):
        hex_to_bytes("0xabc")


# ------------------------------------------------------------------ wire models and header codec

SPEC_ACCEPT: dict[str, Any] = {
    "scheme": "exact",
    "network": "eip155:84532",
    "amount": "10000",
    "asset": "0x036CbD53842c5426634e7929541eC2318f3dCF7e",
    "payTo": "0x209693Bc6afc0C5328bA36FaF03C514EF312287C",
    "maxTimeoutSeconds": 60,
    "extra": {"name": "USDC", "version": "2"},
}
SPEC_REQUIRED: dict[str, Any] = {
    "x402Version": 2,
    "error": "PAYMENT-SIGNATURE header is required",
    "resource": {
        "url": "https://api.example.com/premium-data",
        "description": "Access",
        "mimeType": "application/json",
    },
    "accepts": [SPEC_ACCEPT],
}
SPEC_AUTH = {
    "from": "0x857b06519E91e3A54538791bDbb0E22373e36b66",
    "to": "0x209693Bc6afc0C5328bA36FaF03C514EF312287C",
    "value": "10000",
    "validAfter": "1740672089",
    "validBefore": "1740672154",
    "nonce": "0xf3746613c2d920b5fdabc0856f2aeb2d4f88ee6037b8cc5d04a71a4462f13480",
}


def test_spec_examples_round_trip() -> None:
    req = PaymentRequired.model_validate(SPEC_REQUIRED)
    assert req.wire() == SPEC_REQUIRED
    assert req.accepts[0].amount_int == 10_000
    assert req.accepts[0].extra_str("name") == "USDC"
    assert req.accepts[0].extra_str("missing") is None
    payload = PaymentPayload.model_validate(
        {
            "x402Version": 2,
            "accepted": SPEC_ACCEPT,
            "payload": {"signature": "0x00", "authorization": SPEC_AUTH},
        }
    )
    exact = ExactEip3009Payload.model_validate(payload.payload)
    assert exact.authorization.from_ == SPEC_AUTH["from"]
    assert exact.authorization.wire() == SPEC_AUTH
    fr = FacilitatorRequest.model_validate(
        {
            "x402Version": 2,
            "paymentPayload": payload.wire(),
            "paymentRequirements": SPEC_ACCEPT,
        }
    )
    assert fr.payment_requirements == req.accepts[0]
    permit2 = ExactPermit2Payload.model_validate(
        {
            "signature": "0x2d",
            "permit2Authorization": {
                "permitted": {"token": "0x036CbD53842c5426634e7929541eC2318f3dCF7e", "amount": "10000"},
                "from": SPEC_AUTH["from"],
                "spender": "0x402085c248EeA27D92E8b30b2C58ed07f9E20001",
                "nonce": "33247007178036348590600198031289925668252061821958005840077069883511451257277",
                "deadline": "1740672154",
                "witness": {"to": SPEC_AUTH["to"], "validAfter": "1740672089"},
            },
        }
    )
    assert permit2.permit2_authorization.witness.valid_after == "1740672089"


def test_responses_omit_unset_fields() -> None:
    assert VerifyResponse(is_valid=True, payer="0xabc").wire() == {"isValid": True, "payer": "0xabc"}
    s = SettleResponse(
        success=False, error_reason=errors.INSUFFICIENT_FUNDS, transaction="", network="eip155:84532"
    )
    assert s.wire() == {
        "success": False,
        "errorReason": "insufficient_funds",
        "transaction": "",
        "network": "eip155:84532",
    }


@pytest.mark.parametrize(
    ("patch", "loc"),
    [
        ({"amount": "1.5"}, "amount"),
        ({"amount": "-1"}, "amount"),
        ({"amount": "01"}, "amount"),
        ({"amount": str(2**256)}, "amount"),
        ({"network": "base-sepolia"}, "network"),
        ({"maxTimeoutSeconds": 0}, "maxTimeoutSeconds"),
    ],
)
def test_requirements_reject_bad_values(patch: dict[str, object], loc: str) -> None:
    bad = {**SPEC_ACCEPT, **patch}
    with pytest.raises(ValueError, match=loc):
        PaymentRequired.model_validate({**SPEC_REQUIRED, "accepts": [bad]})


def test_authorization_rejects_bad_values() -> None:
    for patch in ({"nonce": "0x1234"}, {"from": "0x12"}, {"value": "1e6"}):
        with pytest.raises(ValueError, match="authorization"):
            ExactEip3009Payload.model_validate({"signature": "0x00", "authorization": {**SPEC_AUTH, **patch}})
    with pytest.raises(ValueError, match="signature"):
        ExactEip3009Payload.model_validate({"signature": "0xabc", "authorization": SPEC_AUTH})


def test_header_codec() -> None:
    req = PaymentRequired.model_validate(SPEC_REQUIRED)
    assert decode_header(encode_header(req), PaymentRequired) == req
    with pytest.raises(HeaderDecodeError, match="base64"):
        decode_header("not base64!", PaymentRequired)
    with pytest.raises(HeaderDecodeError, match="base64"):
        decode_header(base64.b64encode(b"{not json").decode(), PaymentRequired)
    with pytest.raises(HeaderDecodeError, match="invalid PaymentRequired"):
        decode_header(base64.b64encode(b'{"x402Version":1}').decode(), PaymentRequired)
    with pytest.raises(HeaderDecodeError, match="too large"):
        decode_header("A" * (16 * 1024 + 1), PaymentRequired)


def test_exact_payload_builder() -> None:
    auth = Authorization("0x" + "11" * 20, "0x" + "22" * 20, 7, 1, 2, b"\x03" * 32)
    p = exact_payload(auth, b"\xaa" * 65)
    assert p.wire()["authorization"]["value"] == "7"
    assert p.signature == "0x" + "aa" * 65
