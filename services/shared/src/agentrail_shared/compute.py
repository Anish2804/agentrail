"""ComputeMarketplace client (ADR-044): EIP-712 quote / receipt digests, calldata, reads, wire models.

Hashing conventions shared by buyer, scheduler and worker (ADR-045):
* `input_hash(input)` = keccak256 of the exact input bytes the buyer sends;
* `output_hash(output)` = keccak256 of the exact output bytes the worker returns (canonical JSON);
* `model_id(name)` = keccak256 of the model's manifest id string.

Vectors: `packages/contracts/test/vectors/compute_vectors.json` (ComputeVectors.t.sol), asserted in tests.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import IntEnum
from typing import Final

from eth_account import Account
from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from agentrail_shared.evm import (
    Rpc,
    abi_decode,
    abi_encode,
    encode_call,
    hex_to_bytes,
    keccak,
    recover_digest,
    to_hex,
)

_DOMAIN_TYPEHASH: Final = keccak(
    b"EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"
)
QUOTE_TYPEHASH: Final = keccak(
    b"Quote(address provider,address buyer,bytes32 modelId,bytes32 inputHash,uint128 price,uint48 deadline,"
    b"uint48 expiry,uint256 nonce)"
)
RECEIPT_TYPEHASH: Final = keccak(
    b"Receipt(uint256 jobId,bytes32 modelId,bytes32 inputHash,bytes32 outputHash)"
)
ATTESTATION_TYPEHASH: Final = keccak(
    b"Attestation(uint256 jobId,bytes32 receiptOutputHash,bytes32 outputHash)"
)
QUOTE_TUPLE: Final = "(address,address,bytes32,bytes32,uint128,uint48,uint48,uint256)"


class Status(IntEnum):
    NONE = 0
    CREATED = 1
    SUBMITTED = 2
    FINALIZED = 3
    RECLAIMED = 4
    CHALLENGED = 5  # ADR-047: a bonded challenge awaits M-of-N verifier attestations
    SLASHED = 6  # the provider was proven to have cheated


def input_hash(data: bytes) -> bytes:
    return keccak(data)


def output_hash(data: bytes) -> bytes:
    return keccak(data)


def model_id(name: str) -> bytes:
    return keccak(name.encode())


class _Wire(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, frozen=True, extra="forbid")


class Quote(_Wire):
    """EIP-712 `Quote`, hex strings on the wire (bytes32 as 0x + 64 hex)."""

    provider: str = Field(pattern=r"^0x[0-9a-fA-F]{40}$")
    buyer: str = Field(pattern=r"^0x[0-9a-fA-F]{40}$")
    model_id: str = Field(pattern=r"^0x[0-9a-f]{64}$")
    input_hash: str = Field(pattern=r"^0x[0-9a-f]{64}$")
    price: int = Field(gt=0, lt=1 << 128)
    deadline: int = Field(gt=0, lt=1 << 48)
    expiry: int = Field(gt=0, lt=1 << 48)
    nonce: int = Field(ge=0, lt=1 << 256)

    def as_tuple(self) -> tuple[object, ...]:
        return (
            self.provider,
            self.buyer,
            hex_to_bytes(self.model_id),
            hex_to_bytes(self.input_hash),
            self.price,
            self.deadline,
            self.expiry,
            self.nonce,
        )


class SignedQuote(_Wire):
    quote: Quote
    signature: str = Field(pattern=r"^0x[0-9a-fA-F]{130}$")


def domain_separator(chain_id: int, marketplace: str) -> bytes:
    return keccak(
        abi_encode(
            ["bytes32", "bytes32", "bytes32", "uint256", "address"],
            [_DOMAIN_TYPEHASH, keccak(b"AgentRail ComputeMarketplace"), keccak(b"1"), chain_id, marketplace],
        )
    )


def _typed(chain_id: int, marketplace: str, struct_hash: bytes) -> bytes:
    return keccak(b"\x19\x01" + domain_separator(chain_id, marketplace) + struct_hash)


def quote_digest(q: Quote, chain_id: int, marketplace: str) -> bytes:
    struct = keccak(
        abi_encode(
            ["bytes32", "address", "address", "bytes32", "bytes32", "uint128", "uint48", "uint48", "uint256"],
            [QUOTE_TYPEHASH, *q.as_tuple()],
        )
    )
    return _typed(chain_id, marketplace, struct)


def receipt_digest(
    job_id: int, model: bytes, input_h: bytes, output_h: bytes, *, chain_id: int, marketplace: str
) -> bytes:
    struct = keccak(
        abi_encode(
            ["bytes32", "uint256", "bytes32", "bytes32", "bytes32"],
            [RECEIPT_TYPEHASH, job_id, model, input_h, output_h],
        )
    )
    return _typed(chain_id, marketplace, struct)


def attestation_digest(
    job_id: int, receipt_output_h: bytes, output_h: bytes, *, chain_id: int, marketplace: str
) -> bytes:
    """What a verifier signs after re-running a challenged job (ADR-047): receipt output hash, its own."""
    struct = keccak(
        abi_encode(
            ["bytes32", "uint256", "bytes32", "bytes32"],
            [ATTESTATION_TYPEHASH, job_id, receipt_output_h, output_h],
        )
    )
    return _typed(chain_id, marketplace, struct)


def sign_digest(key: bytes, digest: bytes) -> bytes:
    """r || s || v (65 bytes) over a raw EIP-712 digest (worker keys only; never logged)."""
    sig = Account.unsafe_sign_hash(digest, key)
    r, s, v = int(sig.r), int(sig.s), int(sig.v)
    return r.to_bytes(32, "big") + s.to_bytes(32, "big") + bytes([v])


def quote_signer(sq: SignedQuote, chain_id: int, marketplace: str) -> str | None:
    return recover_digest(quote_digest(sq.quote, chain_id, marketplace), hex_to_bytes(sq.signature))


# ------------------------------------------------------------------ calldata


def create_job_data(sq: SignedQuote) -> bytes:
    args = [sq.quote.as_tuple(), hex_to_bytes(sq.signature)]
    return encode_call(f"createJob({QUOTE_TUPLE},bytes)", [QUOTE_TUPLE, "bytes"], args)


def submit_receipt_data(job_id: int, output_h: bytes, signature: bytes) -> bytes:
    return encode_call(
        "submitReceipt(uint256,bytes32,bytes)", ["uint256", "bytes32", "bytes"], [job_id, output_h, signature]
    )


def finalize_data(job_id: int) -> bytes:
    return encode_call("finalize(uint256)", ["uint256"], [job_id])


def reclaim_data(job_id: int) -> bytes:
    return encode_call("reclaim(uint256)", ["uint256"], [job_id])


def claim_data() -> bytes:
    return encode_call("claim()", [], [])


def transfer_data(to: str, amount: int) -> bytes:
    return encode_call("transfer(address,uint256)", ["address", "uint256"], [to, amount])


def approve_data(spender: str, amount: int) -> bytes:
    return encode_call("approve(address,uint256)", ["address", "uint256"], [spender, amount])


def challenge_data(job_id: int) -> bytes:
    return encode_call("challenge(uint256)", ["uint256"], [job_id])


def resolve_challenge_data(
    job_id: int, output_h: bytes, verifiers: Sequence[str], signatures: Sequence[bytes]
) -> bytes:
    """`verifiers` strictly ascending, `signatures[i]` by `verifiers[i]` (see `disputes.Verdict`)."""
    return encode_call(
        "resolveChallenge(uint256,bytes32,address[],bytes[])",
        ["uint256", "bytes32", "address[]", "bytes[]"],
        [job_id, output_h, list(verifiers), list(signatures)],
    )


def expire_challenge_data(job_id: int) -> bytes:
    return encode_call("expireChallenge(uint256)", ["uint256"], [job_id])


# ------------------------------------------------------------------ reads


@dataclass(frozen=True)
class Job:
    buyer: str
    provider: str
    model_id: bytes
    input_hash: bytes
    output_hash: bytes
    price: int
    collateral: int
    fee: int
    deadline: int
    finalize_after: int
    status: Status


@dataclass(frozen=True)
class Provider:
    signer: str
    active: bool
    unstake_ready_at: int
    completed: int
    missed: int
    stake: int
    locked: int
    unstaking: int


@dataclass(frozen=True)
class Params:
    unstake_delay: int
    challenge_window: int
    fee_bps: int
    collateral_bps: int
    min_stake: int


@dataclass(frozen=True)
class DisputeParams:
    verdict_window: int
    challenge_bond_bps: int
    slash_reward_bps: int
    false_challenge_reward_bps: int
    threshold: int
    min_challenge_bond: int


@dataclass(frozen=True)
class Challenge:
    challenger: str
    bond: int
    verdict_deadline: int
    slash_reward_bps: int
    false_challenge_reward_bps: int


_JOB_T: Final = "(address,address,bytes32,bytes32,bytes32,uint128,uint128,uint128,uint48,uint48,uint8)"
_PROVIDER_T: Final = "(address,bool,uint48,uint64,uint64,uint128,uint128,uint128)"
_DISPUTE_PARAMS_T: Final = "(uint32,uint16,uint16,uint16,uint8,uint128)"
_CHALLENGE_T: Final = "(address,uint128,uint48,uint16,uint16)"
_PARAMS_T: Final = "(uint32,uint32,uint16,uint16,uint128)"


class MarketplaceReader:
    def __init__(self, rpc: Rpc, marketplace: str) -> None:
        self._rpc = rpc
        self.address = marketplace

    async def job(self, job_id: int) -> Job:
        out = await self._rpc.call(self.address, encode_call("jobOf(uint256)", ["uint256"], [job_id]))
        (t,) = abi_decode([_JOB_T], out)
        return Job(t[0], t[1], t[2], t[3], t[4], t[5], t[6], t[7], t[8], t[9], Status(t[10]))

    async def provider(self, address: str) -> Provider:
        out = await self._rpc.call(self.address, encode_call("providerOf(address)", ["address"], [address]))
        (t,) = abi_decode([_PROVIDER_T], out)
        return Provider(*t)

    async def params(self) -> Params:
        (t,) = abi_decode([_PARAMS_T], await self._rpc.call(self.address, encode_call("params()", [], [])))
        return Params(*t)

    async def claimable(self, account: str) -> int:
        out = await self._rpc.call(self.address, encode_call("claimable(address)", ["address"], [account]))
        (v,) = abi_decode(["uint256"], out)
        return int(v)

    async def now(self) -> int:
        """Chain time (latest block timestamp)."""
        return int((await self._rpc.latest_block())["timestamp"], 16)

    async def dispute_params(self) -> DisputeParams:
        out = await self._rpc.call(self.address, encode_call("disputeParams()", [], []))
        (t,) = abi_decode([_DISPUTE_PARAMS_T], out)
        return DisputeParams(*t)

    async def challenge(self, job_id: int) -> Challenge:
        out = await self._rpc.call(self.address, encode_call("challengeOf(uint256)", ["uint256"], [job_id]))
        (t,) = abi_decode([_CHALLENGE_T], out)
        return Challenge(*t)

    async def challenge_bond(self, job_id: int) -> int:
        out = await self._rpc.call(self.address, encode_call("challengeBond(uint256)", ["uint256"], [job_id]))
        (v,) = abi_decode(["uint256"], out)
        return int(v)

    async def is_verifier(self, account: str) -> bool:
        out = await self._rpc.call(self.address, encode_call("isVerifier(address)", ["address"], [account]))
        (v,) = abi_decode(["bool"], out)
        return bool(v)

    async def token_balance(self, account: str) -> int:
        out = await self._rpc.call(
            await self.token(), encode_call("balanceOf(address)", ["address"], [account])
        )
        (v,) = abi_decode(["uint256"], out)
        return int(v)

    async def token_allowance(self, owner: str) -> int:
        """What the marketplace may pull from `owner`."""
        data = encode_call("allowance(address,address)", ["address", "address"], [owner, self.address])
        (v,) = abi_decode(["uint256"], await self._rpc.call(await self.token(), data))
        return int(v)

    async def token(self) -> str:
        (v,) = abi_decode(["address"], await self._rpc.call(self.address, encode_call("token()", [], [])))
        return str(v)


def bytes32_hex(b: bytes) -> str:
    return to_hex(b).lower()
