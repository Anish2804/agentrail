"""Read-only chain access the runtime needs: time, the session's x402 nonces and their use, token domain."""

from __future__ import annotations

from typing import Protocol

from agentrail_shared.evm import Rpc, abi_decode, encode_call


class ChainReader(Protocol):
    async def chain_id(self) -> int: ...
    async def now(self) -> int: ...
    async def x402_nonce(self, validator: str, account: str, signer: str, day: int, slot: int) -> bytes: ...
    async def nonce_used(self, asset: str, account: str, nonce: bytes) -> bool: ...
    async def domain_separator(self, asset: str) -> bytes: ...
    async def per_payment_cap(self, validator: str, account: str, signer: str) -> int: ...


class RpcChainReader:
    def __init__(self, rpc: Rpc) -> None:
        self._rpc = rpc

    async def chain_id(self) -> int:
        return await self._rpc.chain_id()

    async def now(self) -> int:
        """The chain's clock: the session's UTC day comes from block time, not the local clock."""
        return int((await self._rpc.latest_block())["timestamp"], 16)

    async def _call(self, to: str, sig: str, types: list[str], args: list[object], out: str) -> object:
        (value,) = abi_decode([out], await self._rpc.call(to, encode_call(sig, types, args)))
        return value

    async def x402_nonce(self, validator: str, account: str, signer: str, day: int, slot: int) -> bytes:
        v = await self._call(
            validator,
            "x402Nonce(address,address,uint256,uint256)",
            ["address", "address", "uint256", "uint256"],
            [account, signer, day, slot],
            "bytes32",
        )
        return _bytes(v)

    async def nonce_used(self, asset: str, account: str, nonce: bytes) -> bool:
        v = await self._call(
            asset, "authorizationState(address,bytes32)", ["address", "bytes32"], [account, nonce], "bool"
        )
        return bool(v)

    async def domain_separator(self, asset: str) -> bytes:
        return _bytes(await self._call(asset, "DOMAIN_SEPARATOR()", [], [], "bytes32"))

    async def per_payment_cap(self, validator: str, account: str, signer: str) -> int:
        v = await self._call(
            validator,
            "x402PerPaymentCap(address,address)",
            ["address", "address"],
            [account, signer],
            "uint256",
        )
        if not isinstance(v, int):
            raise TypeError("uint256 expected")
        return v


def _bytes(v: object) -> bytes:
    if not isinstance(v, bytes):
        raise TypeError("bytes32 expected")
    return v
