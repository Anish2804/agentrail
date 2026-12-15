"""Building x402 `exact` / EIP-3009 payments.

* AgentRail smart accounts pay through a session key and ERC-1271 (ADR-009, ADR-036): the ERC-3009
  nonce is the session's slot nonce for the current UTC day, and the signature is
  `validator(20) || signer(20) || ECDSA(replaySafeHash)(65) || abi.encode(authorization)(192)
  || abi.encode(slot)(32)`.
* Plain EOAs sign the token's EIP-712 TransferWithAuthorization digest (65 bytes).

Keys are only used in-process to sign; they are never logged or returned.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from eth_account import Account

from agentrail_shared.eip712 import transfer_with_authorization_hash
from agentrail_shared.evm import abi_decode, abi_encode, checksum, keccak, to_hex
from agentrail_shared.x402.models import Eip3009Authorization, ExactEip3009Payload

SECONDS_PER_DAY: Final = 86_400
X402_NONCE_TAG: Final = keccak(b"agentrail.x402.nonce.v1")
_VALIDATOR_DOMAIN_TYPEHASH: Final = keccak(
    b"EIP712Domain(string name,string version,uint256 chainId,address verifyingContract,bytes32 salt)"
)
_MESSAGE_TYPEHASH: Final = keccak(b"AgentRailMessage(bytes32 hash)")
SESSION_1271_SIG_LENGTH: Final = 20 + 20 + 65 + 192 + 32


@dataclass(frozen=True)
class Authorization:
    from_: str
    to: str
    value: int
    valid_after: int
    valid_before: int
    nonce: bytes

    def to_model(self) -> Eip3009Authorization:
        return Eip3009Authorization.model_validate(
            {
                "from": self.from_,
                "to": self.to,
                "value": str(self.value),
                "validAfter": str(self.valid_after),
                "validBefore": str(self.valid_before),
                "nonce": to_hex(self.nonce),
            }
        )

    def digest(self, token_domain_separator: bytes) -> bytes:
        return transfer_with_authorization_hash(
            domain_sep=token_domain_separator,
            from_=self.from_,
            to=self.to,
            value=self.value,
            valid_after=self.valid_after,
            valid_before=self.valid_before,
            nonce=self.nonce,
        )


def session_id(signer: str, session_nonce: int) -> bytes:
    """SessionKeyValidator `_sessionId`: keccak256(abi.encode(signer, uint64 nonce))."""
    return keccak(abi_encode(["address", "uint64"], [signer, session_nonce]))


def x402_nonce(account: str, sid: bytes, day: int, slot: int) -> bytes:
    """SessionKeyValidator `x402Nonce`: ERC-3009 nonce of the `slot`-th 1271 payment on UTC `day`."""
    return keccak(
        abi_encode(
            ["bytes32", "address", "bytes32", "uint256", "uint256"], [X402_NONCE_TAG, account, sid, day, slot]
        )
    )


def utc_day(unix_seconds: int) -> int:
    return unix_seconds // SECONDS_PER_DAY


def replay_safe_hash(chain_id: int, validator: str, account: str, digest: bytes) -> bytes:
    """SessionKeyValidator `replaySafeHash(account, hash)`: binds chain, validator and account."""
    domain = keccak(
        abi_encode(
            ["bytes32", "bytes32", "bytes32", "uint256", "address", "bytes32"],
            [
                _VALIDATOR_DOMAIN_TYPEHASH,
                keccak(b"AgentRail SessionKeyValidator"),
                keccak(b"1"),
                chain_id,
                validator,
                int(account, 16).to_bytes(32),
            ],
        )
    )
    return keccak(
        b"\x19\x01" + domain + keccak(abi_encode(["bytes32", "bytes32"], [_MESSAGE_TYPEHASH, digest]))
    )


def _sign_digest(private_key: bytes, digest: bytes) -> bytes:
    signed = Account.unsafe_sign_hash(digest, private_key)
    r, s, v = int(signed.r), int(signed.s), int(signed.v)
    return r.to_bytes(32) + s.to_bytes(32) + bytes([v])


def session_signature(
    *,
    chain_id: int,
    validator: str,
    session_key: bytes,
    auth: Authorization,
    slot: int,
    token_domain_separator: bytes,
) -> bytes:
    """ERC-1271 signature for `transferWithAuthorization(..., bytes)` from an AgentRail account."""
    signer = Account.from_key(session_key).address
    safe = replay_safe_hash(chain_id, validator, auth.from_, auth.digest(token_domain_separator))
    preimage = abi_encode(
        ["address", "address", "uint256", "uint256", "uint256", "bytes32"],
        [auth.from_, auth.to, auth.value, auth.valid_after, auth.valid_before, auth.nonce],
    )
    return (
        bytes.fromhex(validator[2:])
        + bytes.fromhex(signer[2:])
        + _sign_digest(session_key, safe)
        + preimage
        + abi_encode(["uint256"], [slot])
    )


def eoa_signature(*, private_key: bytes, auth: Authorization, token_domain_separator: bytes) -> bytes:
    return _sign_digest(private_key, auth.digest(token_domain_separator))


def exact_payload(auth: Authorization, signature: bytes) -> ExactEip3009Payload:
    return ExactEip3009Payload(signature=to_hex(signature), authorization=auth.to_model())


@dataclass(frozen=True)
class SessionSignatureParts:
    validator: str
    signer: str
    slot: int
    authorization: Authorization


def parse_session_signature(sig: bytes) -> SessionSignatureParts | None:
    """Recognize an AgentRail session 1271 signature (diagnostics only; the chain decides)."""
    if len(sig) != SESSION_1271_SIG_LENGTH:
        return None
    from_, to, value, va, vb, nonce = abi_decode(
        ["address", "address", "uint256", "uint256", "uint256", "bytes32"], sig[105:297]
    )
    (slot,) = abi_decode(["uint256"], sig[297:])
    return SessionSignatureParts(
        validator=checksum(to_hex(sig[:20])),
        signer=checksum(to_hex(sig[20:40])),
        slot=int(slot),
        authorization=Authorization(
            checksum(from_), checksum(to), int(value), int(va), int(vb), bytes(nonce)
        ),
    )
