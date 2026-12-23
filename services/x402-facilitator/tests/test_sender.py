"""TxSender: EIP-1559 fields, nonce under the Redis lock, fee bumps, rejection vs. uncertain broadcast;
config."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from eth_account import Account
from eth_account.typed_transactions.typed_transaction import TypedTransaction
from hexbytes import HexBytes
from pydantic import ValidationError
from redis.asyncio import Redis

from agentrail_facilitator.config import BASE_SEPOLIA_USDC
from agentrail_facilitator.sender import BroadcastUncertainError, SendRejectedError, SentTx, TxSender, bump
from agentrail_shared.evm import Rpc, RpcError, hex_to_bytes

from .conftest import settings

pytestmark = pytest.mark.anyio
KEY = "0x" + "ab" * 32


class FakeRpc(Rpc):
    def __init__(self) -> None:
        self.raw: list[bytes] = []
        self.nonce = 5
        self.estimate: int | Exception = 60_000
        self.estimated_at: str | None = None
        self.send_error: Exception | None = None

    async def request(self, method: str, params: Sequence[object] = ()) -> Any:
        raise AssertionError(method)

    async def latest_block(self) -> Mapping[str, Any]:
        return {"baseFeePerGas": hex(10**9), "timestamp": "0x1"}

    async def max_priority_fee(self) -> int:
        return 10**8

    async def estimate_gas(self, tx: Mapping[str, str], block: str | None = None) -> int:
        self.estimated_at = block
        if isinstance(self.estimate, Exception):
            raise self.estimate
        return self.estimate

    async def transaction_count(self, address: str, block: str = "pending") -> int:
        await asyncio.sleep(0.01)  # widen the race window: the lock must serialize allocations
        return self.nonce + len(self.raw)

    async def send_raw_transaction(self, raw: bytes) -> str:
        if self.send_error is not None:
            raise self.send_error
        self.raw.append(raw)
        return "0x"


def decoded(raw: bytes) -> dict[str, Any]:
    tx: dict[str, Any] = TypedTransaction.from_bytes(HexBytes(raw)).as_dict()
    return tx


async def nothing(_: SentTx) -> None:
    return None


async def test_send_signs_eip1559_with_locked_nonces(redis: Redis) -> None:
    rpc = FakeRpc()
    s = TxSender(rpc, KEY, 31337, redis, max_gas=400_000, max_fee_per_gas=50 * 10**9)
    sent = await asyncio.gather(*(s.send("0x" + "11" * 20, b"\x01\x02", nothing) for _ in range(5)))
    assert sorted(t.nonce for t in sent) == [5, 6, 7, 8, 9]
    tx = decoded(rpc.raw[0])
    assert (tx["chainId"], tx["gas"], tx["maxFeePerGas"], tx["maxPriorityFeePerGas"]) == (
        31337,
        72_000,
        2 * 10**9 + 10**8,
        10**8,
    )
    recovered = Account.recover_transaction(rpc.raw[0])
    assert recovered == s.address


async def test_replace_bumps_fees_same_nonce(redis: Redis) -> None:
    rpc = FakeRpc()
    s = TxSender(rpc, KEY, 31337, redis, max_gas=400_000, max_fee_per_gas=50 * 10**9)
    seen: list[SentTx] = []

    async def record(t: SentTx) -> None:
        seen.append(t)

    t = await s.replace(
        "0x" + "11" * 20, b"", nonce=3, prev_max_fee=4 * 10**9, prev_priority=10**9, on_signed=record
    )
    assert seen == [t]
    assert (t.nonce, t.max_priority_fee_per_gas, t.max_fee_per_gas) == (3, 1_125_000_000, 4_500_000_000)
    assert bump(1) == 2
    assert rpc.estimated_at == "latest"  # in pending state the replaced transaction has already run


async def test_rejections_and_uncertain_broadcast(redis: Redis) -> None:
    rpc = FakeRpc()
    s = TxSender(rpc, KEY, 31337, redis, max_gas=100_000, max_fee_per_gas=50 * 10**9)
    rpc.estimate = RpcError(3, "execution reverted", "0x")
    with pytest.raises(SendRejectedError, match="would revert"):
        await s.send("0x" + "11" * 20, b"", nothing)
    rpc.estimate = 90_000  # *1.2 > cap
    with pytest.raises(SendRejectedError, match="above cap"):
        await s.send("0x" + "11" * 20, b"", nothing)
    rpc.estimate = 50_000
    rpc.send_error = RpcError(-32000, "nonce too low")
    with pytest.raises(SendRejectedError, match="node refused"):
        await s.send("0x" + "11" * 20, b"", nothing)
    rpc.send_error = TimeoutError("read timeout")
    recorded: list[SentTx] = []

    async def record(t: SentTx) -> None:
        recorded.append(t)

    with pytest.raises(BroadcastUncertainError):
        await s.send("0x" + "11" * 20, b"", record)
    assert len(recorded) == 1  # the hash was recorded before the broadcast attempt


def test_settings() -> None:
    with pytest.raises(ValidationError, match="not allowed"):
        settings(chain_id=8453)
    with pytest.raises(ValidationError, match="32-byte"):
        settings(private_key="0x1234")
    with pytest.raises(ValidationError, match="bad asset"):
        settings(FACILITATOR_ASSETS=json.dumps([{"address": "0x12", "name": "x", "version": "1"}]))
    with pytest.raises(ValidationError, match="required off Base Sepolia"):
        settings(FACILITATOR_ASSETS="")
    base = settings(chain_id=84532, FACILITATOR_ASSETS="", api_keys=" a, ,b ")
    assert base.assets[0].address == BASE_SEPOLIA_USDC
    assert base.bearer_keys == frozenset({"a", "b"})
    assert base.network == "eip155:84532"
    assert "ab" * 32 not in repr(base)
    assert base.asset(BASE_SEPOLIA_USDC.lower()) is not None
    assert hex_to_bytes("0x") == b""
