"""EIP-712 hashing for the payment messages AgentRail handles: ERC-3009 TransferWithAuthorization
(USDC) and the Permit2 PermitWitnessTransferFrom used by x402's `x402ExactPermit2Proxy` (witness
`Witness(address to,uint256 validAfter)`, x402 v2 exact EVM scheme)."""

from __future__ import annotations

from typing import Final

from agentrail_shared.evm import abi_encode, keccak

EIP712_DOMAIN_TYPEHASH: Final = keccak(
    b"EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"
)
TRANSFER_WITH_AUTHORIZATION_TYPEHASH: Final = keccak(
    b"TransferWithAuthorization(address from,address to,uint256 value,uint256 validAfter,uint256 validBefore,"
    b"bytes32 nonce)"
)

# Permit2 (SignatureTransfer) with the x402 witness
PERMIT2_DOMAIN_TYPEHASH: Final = keccak(
    b"EIP712Domain(string name,uint256 chainId,address verifyingContract)"
)
TOKEN_PERMISSIONS_TYPEHASH: Final = keccak(b"TokenPermissions(address token,uint256 amount)")
X402_WITNESS_TYPE_STRING: Final = (
    "Witness witness)TokenPermissions(address token,uint256 amount)Witness(address to,uint256 validAfter)"
)
X402_WITNESS_TYPEHASH: Final = keccak(b"Witness(address to,uint256 validAfter)")
PERMIT_WITNESS_TRANSFER_FROM_TYPEHASH: Final = keccak(
    b"PermitWitnessTransferFrom(TokenPermissions permitted,address spender,uint256 nonce,uint256 deadline,"
    + X402_WITNESS_TYPE_STRING.encode()
)


def domain_separator(name: str, version: str, chain_id: int, verifying_contract: str) -> bytes:
    return keccak(
        abi_encode(
            ["bytes32", "bytes32", "bytes32", "uint256", "address"],
            [
                EIP712_DOMAIN_TYPEHASH,
                keccak(name.encode()),
                keccak(version.encode()),
                chain_id,
                verifying_contract,
            ],
        )
    )


def typed_data_hash(domain_sep: bytes, struct_hash: bytes) -> bytes:
    return keccak(b"\x19\x01" + domain_sep + struct_hash)


def transfer_with_authorization_hash(
    *,
    domain_sep: bytes,
    from_: str,
    to: str,
    value: int,
    valid_after: int,
    valid_before: int,
    nonce: bytes,
) -> bytes:
    struct = keccak(
        abi_encode(
            ["bytes32", "address", "address", "uint256", "uint256", "uint256", "bytes32"],
            [TRANSFER_WITH_AUTHORIZATION_TYPEHASH, from_, to, value, valid_after, valid_before, nonce],
        )
    )
    return typed_data_hash(domain_sep, struct)


def permit2_domain_separator(chain_id: int, permit2: str) -> bytes:
    return keccak(
        abi_encode(
            ["bytes32", "bytes32", "uint256", "address"],
            [PERMIT2_DOMAIN_TYPEHASH, keccak(b"Permit2"), chain_id, permit2],
        )
    )


def permit2_witness_hash(
    *,
    chain_id: int,
    permit2: str,
    token: str,
    amount: int,
    spender: str,
    nonce: int,
    deadline: int,
    to: str,
    valid_after: int,
) -> bytes:
    permitted = keccak(
        abi_encode(["bytes32", "address", "uint256"], [TOKEN_PERMISSIONS_TYPEHASH, token, amount])
    )
    witness = keccak(abi_encode(["bytes32", "address", "uint256"], [X402_WITNESS_TYPEHASH, to, valid_after]))
    struct = keccak(
        abi_encode(
            ["bytes32", "bytes32", "address", "uint256", "uint256", "bytes32"],
            [PERMIT_WITNESS_TRANSFER_FROM_TYPEHASH, permitted, spender, nonce, deadline, witness],
        )
    )
    return typed_data_hash(permit2_domain_separator(chain_id, permit2), struct)
