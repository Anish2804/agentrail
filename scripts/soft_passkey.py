"""Software passkey for tests and local gates: signs like a browser authenticator, with a known P-256 key.

    python -m scripts.soft_passkey approve --key 0x5EED... --validator 0x... --account 0x... \\
        --chain-id 31337 --intent-hash 0x...

prints the owner approval signature for `approval_digest(intentHash)` (ADR-042):
`validator || abi.encode(r, s, challengeIndex, typeIndex, authenticatorData, clientDataJSON)`.
Test keys only (the public Anvil demo passkey): a real owner signs in the browser with a platform
passkey, and this file never sees it.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json

from Crypto.Hash import SHA256
from Crypto.PublicKey import ECC
from Crypto.Signature import DSS

from agentrail_api.approvals import approval_digest
from agentrail_shared.evm import abi_encode, hex_to_bytes, keccak, to_hex

P256_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
_DOMAIN_TYPEHASH = keccak(
    b"EIP712Domain(string name,string version,uint256 chainId,address verifyingContract,bytes32 salt)"
)
_MESSAGE_TYPEHASH = keccak(b"AgentRailMessage(bytes32 hash)")
FLAGS_UP_UV = 0x05


def replay_safe_hash(validator: str, account: str, chain_id: int, digest: bytes) -> bytes:
    """PasskeyValidator.replaySafeHash(account, digest): the challenge the passkey signs for ERC-1271."""
    domain = keccak(
        abi_encode(
            ["bytes32", "bytes32", "bytes32", "uint256", "address", "bytes32"],
            [
                _DOMAIN_TYPEHASH,
                keccak(b"AgentRail PasskeyValidator"),
                keccak(b"1"),
                chain_id,
                validator,
                bytes(12) + hex_to_bytes(account),
            ],
        )
    )
    return keccak(
        b"\x19\x01" + domain + keccak(abi_encode(["bytes32", "bytes32"], [_MESSAGE_TYPEHASH, digest]))
    )


def webauthn_assertion(
    key: int, challenge: bytes, *, origin: str = "http://localhost:13000", counter: int = 1
) -> bytes:
    """abi.encode(r, s, challengeIndex, typeIndex, authenticatorData, clientDataJSON), low-s, UP|UV flags."""
    b64 = base64.urlsafe_b64encode(challenge).rstrip(b"=").decode()
    client_data = json.dumps(
        {"type": "webauthn.get", "challenge": b64, "origin": origin, "crossOrigin": False},
        separators=(",", ":"),
    )
    rp_id = origin.split("://", 1)[1].split(":", 1)[0]
    auth_data = hashlib.sha256(rp_id.encode()).digest() + bytes([FLAGS_UP_UV]) + counter.to_bytes(4, "big")
    signed = auth_data + hashlib.sha256(client_data.encode()).digest()
    sig = DSS.new(ECC.construct(curve="P-256", d=key), "deterministic-rfc6979").sign(SHA256.new(signed))
    r, s = int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")
    s = min(s, P256_N - s)
    return abi_encode(
        ["uint256", "uint256", "uint256", "uint256", "bytes", "string"],
        [
            r,
            s,
            client_data.index('"challenge":"'),
            client_data.index('"type":"webauthn.get"'),
            auth_data,
            client_data,
        ],
    )


def owner_approval(key: int, *, validator: str, account: str, chain_id: int, intent_hash: str) -> bytes:
    digest = approval_digest(intent_hash, chain_id, account)
    challenge = replay_safe_hash(validator, account, chain_id, digest)
    return hex_to_bytes(validator) + webauthn_assertion(key, challenge)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("approve", help="owner approval signature for an approval request")
    a.add_argument("--key", required=True, help="P-256 private key (hex); test keys only")
    a.add_argument("--validator", required=True)
    a.add_argument("--account", required=True)
    a.add_argument("--chain-id", type=int, required=True)
    a.add_argument("--intent-hash", required=True)
    args = p.parse_args()
    sig = owner_approval(
        int(args.key, 16),
        validator=args.validator,
        account=args.account,
        chain_id=args.chain_id,
        intent_hash=args.intent_hash,
    )
    print(to_hex(sig))


if __name__ == "__main__":
    main()
