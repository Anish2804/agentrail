"""Chain reads of the indexer: headers and logs, always tied to one block hash or checked against one."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Protocol

from agentrail_shared.evm import Rpc, hex_to_bytes, keccak

Topics = tuple[tuple[str, ...] | None, ...]
_BLOOM_BITS: Final = 2048


class NotReadyError(Exception):
    """The node cannot answer consistently right now (lagging, or a reorg mid-read): retry later."""


@dataclass(frozen=True)
class Header:
    number: int
    hash: str
    parent_hash: str
    timestamp: int
    bloom: int

    @classmethod
    def parse(cls, b: Mapping[str, Any]) -> Header:
        return cls(
            int(b["number"], 16),
            str(b["hash"]),
            str(b["parentHash"]),
            int(b["timestamp"], 16),
            int(b["logsBloom"], 16),
        )


@dataclass(frozen=True)
class Log:
    address: str
    topics: tuple[str, ...]
    data: bytes
    block_number: int
    block_hash: str
    tx_hash: str
    log_index: int

    @classmethod
    def parse(cls, r: Mapping[str, Any]) -> Log:
        return cls(
            str(r["address"]),
            tuple(str(t).lower() for t in r["topics"]),
            hex_to_bytes(r["data"]),
            int(r["blockNumber"], 16),
            str(r["blockHash"]),
            str(r["transactionHash"]),
            int(r["logIndex"], 16),
        )


@dataclass(frozen=True)
class LogQuery:
    addresses: tuple[str, ...]
    topics: Topics

    def params(self) -> dict[str, Any]:
        return {
            "address": list(self.addresses),
            "topics": [list(t) if t is not None else None for t in self.topics],
        }

    def may_match(self, bloom: int) -> bool:
        """False only if the block cannot contain a matching log (yellow paper 4.3.1 bloom)."""
        if not any(_in_bloom(bloom, a) for a in self.addresses):
            return False
        return all(alts is None or any(_in_bloom(bloom, t) for t in alts) for alts in self.topics)


def _in_bloom(bloom: int, value: str) -> bool:
    h = keccak(hex_to_bytes(value))
    bits = (int.from_bytes(h[i : i + 2]) % _BLOOM_BITS for i in (0, 2, 4))
    return all(bloom >> b & 1 for b in bits)


class Node(Protocol):
    async def header(self, number: int | None) -> Header | None: ...
    async def logs_at(self, block_hash: str, q: LogQuery) -> list[Log]: ...
    async def logs_in(self, first: int, last: int, q: LogQuery) -> list[Log]: ...


class RpcNode:
    def __init__(self, rpc: Rpc) -> None:
        self._rpc = rpc

    async def header(self, number: int | None) -> Header | None:
        """`None` asks for the latest block; returns None if the node does not have the block."""
        tag = "latest" if number is None else hex(number)
        b = await self._rpc.request("eth_getBlockByNumber", [tag, False])
        return None if b is None else Header.parse(b)

    async def _logs(self, where: Mapping[str, str], q: LogQuery) -> list[Log]:
        rows: Sequence[Mapping[str, Any]] = await self._rpc.request("eth_getLogs", [{**where, **q.params()}])
        if any(r.get("removed") for r in rows):
            raise NotReadyError("node returned removed logs")
        return [Log.parse(r) for r in rows]

    async def logs_at(self, block_hash: str, q: LogQuery) -> list[Log]:
        return await self._logs({"blockHash": block_hash}, q)

    async def logs_in(self, first: int, last: int, q: LogQuery) -> list[Log]:
        return await self._logs({"fromBlock": hex(first), "toBlock": hex(last)}, q)
