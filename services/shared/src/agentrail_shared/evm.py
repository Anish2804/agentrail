"""Minimal EVM helpers: hashing, addresses, ABI calls, signature recovery and an async JSON-RPC client.

Deliberately small (no web3.py): every call AgentRail services make is listed here, typed and testable.
"""

from __future__ import annotations

import asyncio
import itertools
import random
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, cast

import httpx
from eth_abi.abi import decode as _abi_decode
from eth_abi.abi import encode as _abi_encode
from eth_keys.datatypes import Signature
from eth_keys.exceptions import BadSignature
from eth_utils.address import to_checksum_address
from eth_utils.crypto import keccak as _keccak

ADDRESS_RE: Final = re.compile(r"^0x[0-9a-fA-F]{40}$")
HEX_RE: Final = re.compile(r"^0x(?:[0-9a-fA-F]{2})*$")
BYTES32_RE: Final = re.compile(r"^0x[0-9a-fA-F]{64}$")
ZERO_ADDRESS: Final = "0x0000000000000000000000000000000000000000"
_DIGEST_LEN: Final = 32
_SIG_LEN: Final = 65
SECP256K1_HALF_N: Final = 0x7FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF5D576E7357A4501DDFE92F46681B20A0


def keccak(data: bytes) -> bytes:
    return _keccak(data)


def checksum(address: str) -> str:
    if not ADDRESS_RE.fullmatch(address):
        raise ValueError(f"not an address: {address!r}")
    return str(to_checksum_address(address))


def same_address(a: str, b: str) -> bool:
    return a.lower() == b.lower()


def hex_to_bytes(value: str) -> bytes:
    if not HEX_RE.fullmatch(value):
        raise ValueError("not 0x-prefixed even-length hex")
    return bytes.fromhex(value[2:])


def to_hex(data: bytes) -> str:
    return "0x" + data.hex()


def selector(signature: str) -> bytes:
    return keccak(signature.encode())[:4]


def encode_call(signature: str, types: Sequence[str], args: Sequence[Any]) -> bytes:
    """`signature`: canonical function signature, e.g. "balanceOf(address)"; `types`: its argument types."""
    return selector(signature) + abi_encode(types, args)


def abi_encode(types: Sequence[str], values: Sequence[Any]) -> bytes:
    return bytes(_abi_encode(list(types), list(values)))


def abi_decode(types: Sequence[str], data: bytes) -> tuple[Any, ...]:
    return tuple(_abi_decode(list(types), data))


def recover_digest(digest: bytes, signature: bytes) -> str | None:
    """ecrecover of a 32-byte digest and a 65-byte r||s||v signature. None if malformed or high-s (EIP-2)."""
    if len(digest) != _DIGEST_LEN or len(signature) != _SIG_LEN:
        return None
    r, s, v = int.from_bytes(signature[:32]), int.from_bytes(signature[32:64]), signature[64]
    if v in (27, 28):
        v -= 27
    if v not in (0, 1) or r <= 0 or not 0 < s <= SECP256K1_HALF_N:
        return None
    try:
        sig = Signature(vrs=(v, r, s))
        return str(sig.recover_public_key_from_msg_hash(digest).to_checksum_address())
    except (BadSignature, ValueError):
        return None


# ---------------------------------------------------------------------------------------------- JSON-RPC


class RpcError(Exception):
    """A JSON-RPC error object returned by the node (`data` holds revert data for eth_call / estimateGas)."""

    def __init__(self, code: int, message: str, data: object = None) -> None:
        super().__init__(f"rpc error {code}: {message}")
        self.code = code
        self.message = message
        self.data = data

    @property
    def revert_data(self) -> bytes | None:
        d = self.data
        if isinstance(d, Mapping):
            d = cast(Mapping[str, object], d).get("data")
        if isinstance(d, str) and HEX_RE.fullmatch(d):
            return hex_to_bytes(d)
        return None


@dataclass(frozen=True)
class Receipt:
    transaction_hash: str
    status: int
    block_number: int
    gas_used: int
    logs: tuple[Mapping[str, Any], ...]


BUSY_WAITS_S = (0.25, 0.5, 1.0, 2.0)
"""Pauses before asking a node again that answered 429 (too many requests)."""
_sleep = asyncio.sleep


class Rpc:
    """Async JSON-RPC client over HTTP. One instance per service; closes with `aclose()`."""

    def __init__(self, url: str, *, timeout: float = 10.0, client: httpx.AsyncClient | None = None) -> None:
        self._url = url
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._ids = itertools.count(1)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def request(self, method: str, params: Sequence[object] = ()) -> Any:
        body = {"jsonrpc": "2.0", "id": next(self._ids), "method": method, "params": list(params)}
        resp = await self._client.post(self._url, json=body)
        for wait in BUSY_WAITS_S:
            if resp.status_code != httpx.codes.TOO_MANY_REQUESTS:
                break
            # refused, so not processed: repeating is safe for every method, sending transactions too
            await _sleep(wait * random.uniform(1, 1.25))  # noqa: S311 (spreads callers, no secret)
            resp = await self._client.post(self._url, json=body)
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, dict):
            raise RpcError(-32603, "malformed JSON-RPC response")
        if payload.get("error") is not None:
            err = payload["error"]
            raise RpcError(int(err.get("code", -32603)), str(err.get("message", "")), err.get("data"))
        return payload.get("result")

    async def chain_id(self) -> int:
        return int(await self.request("eth_chainId"), 16)

    async def block_number(self) -> int:
        return int(await self.request("eth_blockNumber"), 16)

    async def latest_block(self) -> Mapping[str, Any]:
        block = await self.request("eth_getBlockByNumber", ["latest", False])
        return cast(Mapping[str, Any], block)

    async def block_hash(self, number: int) -> str | None:
        block = await self.request("eth_getBlockByNumber", [hex(number), False])
        return None if block is None else str(block["hash"])

    async def call(self, to: str, data: bytes, *, sender: str | None = None, block: str = "latest") -> bytes:
        tx: dict[str, str] = {"to": to, "data": to_hex(data)}
        if sender is not None:
            tx["from"] = sender
        return hex_to_bytes(await self.request("eth_call", [tx, block]))

    async def estimate_gas(self, tx: Mapping[str, str], block: str | None = None) -> int:
        """`block` None: the node's default, which is the pending state on some nodes."""
        return int(await self.request("eth_estimateGas", [dict(tx)] + ([block] if block else [])), 16)

    async def get_code(self, address: str) -> bytes:
        return hex_to_bytes(await self.request("eth_getCode", [address, "latest"]))

    async def balance(self, address: str) -> int:
        return int(await self.request("eth_getBalance", [address, "latest"]), 16)

    async def transaction_count(self, address: str, block: str = "pending") -> int:
        return int(await self.request("eth_getTransactionCount", [address, block]), 16)

    async def max_priority_fee(self) -> int:
        return int(await self.request("eth_maxPriorityFeePerGas"), 16)

    async def send_raw_transaction(self, raw: bytes) -> str:
        return str(await self.request("eth_sendRawTransaction", [to_hex(raw)]))

    async def receipt(self, tx_hash: str) -> Receipt | None:
        r = await self.request("eth_getTransactionReceipt", [tx_hash])
        if r is None:
            return None
        return Receipt(
            transaction_hash=str(r["transactionHash"]),
            status=int(r["status"], 16),
            block_number=int(r["blockNumber"], 16),
            gas_used=int(r["gasUsed"], 16),
            logs=tuple(r.get("logs") or ()),
        )

    async def transaction(self, tx_hash: str) -> Mapping[str, Any] | None:
        tx = await self.request("eth_getTransactionByHash", [tx_hash])
        return cast(Mapping[str, Any] | None, tx)
