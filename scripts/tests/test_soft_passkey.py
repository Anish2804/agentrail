"""The Python side of owner-signed approvals (ADR-042) against the forge vector (ApprovalVectors.t.sol)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from Crypto.Hash import SHA256
from Crypto.PublicKey import ECC
from Crypto.Signature import DSS

from agentrail_api.approvals import approval_digest
from agentrail_shared.evm import abi_decode, hex_to_bytes, to_hex
from scripts.soft_passkey import replay_safe_hash, webauthn_assertion

VECTORS = Path(__file__).resolve().parents[2] / "packages/contracts/test/vectors/approval_vectors.json"
OWNER_KEY = 0xA11CE0FA9E5  # AgentRailTest.OWNER_KEY (test key)


@pytest.fixture(scope="module")
def v() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(VECTORS.read_text())
    return data


def test_approval_digest_matches_solidity(v: dict[str, Any]) -> None:
    assert to_hex(approval_digest(v["intentHash"], v["chainId"], v["account"])) == v["approvalDigest"]


def test_replay_safe_hash_matches_the_validator(v: dict[str, Any]) -> None:
    got = replay_safe_hash(v["ownerValidator"], v["account"], v["chainId"], hex_to_bytes(v["approvalDigest"]))
    assert to_hex(got) == v["replaySafeHash"]


def test_soft_passkey_signs_what_the_account_accepted(v: dict[str, Any]) -> None:
    sig = hex_to_bytes(v["signature"])
    assert sig[:20] == hex_to_bytes(v["ownerValidator"])
    want = abi_decode(["uint256", "uint256", "uint256", "uint256", "bytes", "string"], sig[20:])
    challenge = hex_to_bytes(v["replaySafeHash"])
    got = abi_decode(
        ["uint256", "uint256", "uint256", "uint256", "bytes", "string"],
        webauthn_assertion(OWNER_KEY, challenge, origin="https://console.agentrail.dev", counter=7),
    )
    # same authenticatorData, clientDataJSON and indices as the assertion the account accepted on-chain
    assert got[2:] == want[2:]
    # and a valid low-s P-256 signature by the owner key over that same message
    pub = ECC.construct(curve="P-256", d=OWNER_KEY).public_key()
    msg = got[4] + hashlib.sha256(got[5].encode()).digest()
    DSS.new(pub, "fips-186-3").verify(
        SHA256.new(msg), got[0].to_bytes(32, "big") + got[1].to_bytes(32, "big")
    )
    assert got[1] <= 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551 // 2
