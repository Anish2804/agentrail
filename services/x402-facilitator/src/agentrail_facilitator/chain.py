"""Read-side chain access for verification and reconciliation. `Chain` is the seam the scheme logic and the
reconciler use; `RpcChain` implements it over JSON-RPC. Time always comes from the chain (latest block), never
the host clock."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Protocol

from agentrail_facilitator.config import PERMIT2
from agentrail_shared.evm import Rpc, RpcError, abi_decode, encode_call, hex_to_bytes, keccak, to_hex

AUTHORIZATION_USED_TOPIC: Final = "0x" + keccak(b"AuthorizationUsed(address,bytes32)").hex()

# Revert reasons we can name. MockUSDC uses custom errors; Circle FiatToken uses Error(string).
_CUSTOM_ERRORS: Final = {
    keccak(b"AuthorizationNotYetValid()")[:4]: "authorization not yet valid",
    keccak(b"AuthorizationExpired()")[:4]: "authorization expired",
    keccak(b"AuthorizationAlreadyUsed()")[:4]: "authorization already used",
    keccak(b"InvalidSignature()")[:4]: "invalid signature",
    keccak(b"ERC20InsufficientBalance(address,uint256,uint256)")[:4]: "insufficient balance",
    keccak(b"InvalidNonce()")[:4]: "permit2 nonce already used",
    keccak(b"SignatureExpired(uint256)")[:4]: "permit2 signature expired",
    keccak(b"InvalidSigner()")[:4]: "invalid signature",
    keccak(b"InvalidSignatureLength()")[:4]: "invalid signature",
    keccak(b"InvalidContractSignature()")[:4]: "invalid signature",
}
_ERROR_STRING: Final = keccak(b"Error(string)")[:4]


def decode_revert(data: bytes | None) -> str:
    if not data:
        return "reverted without data"
    if data[:4] == _ERROR_STRING:
        try:
            (msg,) = abi_decode(["string"], data[4:])
            return str(msg)[:200]
        except Exception:
            return "reverted (malformed Error(string))"
    return _CUSTOM_ERRORS.get(data[:4], f"reverted ({to_hex(data[:4])})")


@dataclass(frozen=True)
class Simulation:
    ok: bool
    reason: str = ""


class Chain(Protocol):
    chain_id: int

    async def now(self) -> int: ...
    async def has_code(self, address: str) -> bool: ...
    async def token_balance(self, token: str, owner: str) -> int: ...
    async def authorization_state(self, token: str, authorizer: str, nonce: bytes) -> bool: ...
    async def permit2_allowance(self, token: str, owner: str) -> int: ...
    async def permit2_nonce_used(self, owner: str, nonce: int) -> bool: ...
    async def simulate(self, to: str, data: bytes) -> Simulation: ...
    async def authorization_used_tx(
        self, token: str, authorizer: str, nonce: bytes, from_block: int
    ) -> str | None: ...


class RpcChain:
    """`Chain` over JSON-RPC. `caller` is the address simulations run from (the settlement signer)."""

    def __init__(self, rpc: Rpc, chain_id: int, caller: str) -> None:
        self._rpc = rpc
        self.chain_id = chain_id
        self._caller = caller

    async def now(self) -> int:
        return int((await self._rpc.latest_block())["timestamp"], 16)

    async def has_code(self, address: str) -> bool:
        return len(await self._rpc.get_code(address)) > 0

    async def _uint(self, to: str, data: bytes) -> int:
        (v,) = abi_decode(["uint256"], await self._rpc.call(to, data))
        return int(v)

    async def token_balance(self, token: str, owner: str) -> int:
        return await self._uint(token, encode_call("balanceOf(address)", ["address"], [owner]))

    async def authorization_state(self, token: str, authorizer: str, nonce: bytes) -> bool:
        data = encode_call("authorizationState(address,bytes32)", ["address", "bytes32"], [authorizer, nonce])
        return await self._uint(token, data) != 0

    async def permit2_allowance(self, token: str, owner: str) -> int:
        return await self._uint(
            token, encode_call("allowance(address,address)", ["address", "address"], [owner, PERMIT2])
        )

    async def permit2_nonce_used(self, owner: str, nonce: int) -> bool:
        word = await self._uint(
            PERMIT2, encode_call("nonceBitmap(address,uint256)", ["address", "uint256"], [owner, nonce >> 8])
        )
        return (word >> (nonce & 0xFF)) & 1 == 1

    async def simulate(self, to: str, data: bytes) -> Simulation:
        try:
            await self._rpc.call(to, data, sender=self._caller)
        except RpcError as e:
            return Simulation(
                False, decode_revert(e.revert_data) if e.revert_data is not None else e.message[:200]
            )
        return Simulation(True)

    async def authorization_used_tx(
        self, token: str, authorizer: str, nonce: bytes, from_block: int
    ) -> str | None:
        logs = await self._rpc.request(
            "eth_getLogs",
            [
                {
                    "address": token,
                    "fromBlock": hex(max(from_block, 0)),
                    "toBlock": "latest",
                    "topics": [
                        AUTHORIZATION_USED_TOPIC,
                        "0x" + "00" * 12 + authorizer[2:].lower(),
                        to_hex(nonce),
                    ],
                }
            ],
        )
        return str(logs[0]["transactionHash"]) if logs else None


def nonce_bytes(nonce_hex: str) -> bytes:
    return hex_to_bytes(nonce_hex)
