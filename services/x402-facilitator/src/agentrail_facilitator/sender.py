"""Settlement transaction sender: one signer, EIP-1559, nonce allocation under a Redis lock (safe across
workers).

The transaction is signed first, so its hash is known before broadcast: callers record it (`on_signed`)
before the node sees it, and an ambiguous broadcast failure still leaves a hash to reconcile against.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Final

from eth_account import Account
from eth_account.signers.local import LocalAccount
from redis.asyncio import Redis

from agentrail_shared.evm import Rpc, RpcError, to_hex

BUMP_PERMILLE: Final = 1125  # +12.5%: the replacement minimum of geth / reth / anvil
LOCK_TIMEOUT_S: Final = 30
LOCK_WAIT_S: Final = 15


class SendRejectedError(Exception):
    """The transaction would revert (gas estimation failed) or the node refused it: nothing was broadcast."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class BroadcastUncertainError(Exception):
    """Signed and possibly broadcast, but the node's answer was lost (timeout, connection drop)."""


@dataclass(frozen=True)
class SentTx:
    hash: str
    nonce: int
    max_fee_per_gas: int
    max_priority_fee_per_gas: int


OnSigned = Callable[[SentTx], Awaitable[None]]


def bump(value: int) -> int:
    return max(value + 1, (value * BUMP_PERMILLE + 999) // 1000)


class TxSender:
    def __init__(
        self, rpc: Rpc, private_key: str, chain_id: int, redis: Redis, *, max_gas: int, max_fee_per_gas: int
    ) -> None:
        self._rpc = rpc
        self._account: LocalAccount = Account.from_key(private_key)
        self._chain_id = chain_id
        self._redis = redis
        self._max_gas = max_gas
        self._max_fee = max_fee_per_gas

    @property
    def address(self) -> str:
        return str(self._account.address)

    async def _fees(self) -> tuple[int, int]:
        base = int((await self._rpc.latest_block())["baseFeePerGas"], 16)
        priority = await self._rpc.max_priority_fee()
        return min(2 * base + priority, self._max_fee), min(priority, self._max_fee)

    async def _gas(self, to: str, data: bytes, block: str | None = None) -> int:
        try:
            est = await self._rpc.estimate_gas({"from": self.address, "to": to, "data": to_hex(data)}, block)
        except RpcError as e:
            raise SendRejectedError(f"would revert: {e.message[:160]}") from e
        gas = est * 6 // 5
        if gas > self._max_gas:
            raise SendRejectedError(f"gas {gas} above cap {self._max_gas}")
        return gas

    def _sign(self, tx: dict[str, Any]) -> tuple[bytes, SentTx]:
        signed = self._account.sign_transaction(tx)
        sent = SentTx(to_hex(bytes(signed.hash)), tx["nonce"], tx["maxFeePerGas"], tx["maxPriorityFeePerGas"])
        return bytes(signed.raw_transaction), sent

    async def _broadcast(self, raw: bytes, sent: SentTx) -> SentTx:
        try:
            await self._rpc.send_raw_transaction(raw)
        except RpcError as e:
            raise SendRejectedError(f"node refused: {e.message[:160]}") from e
        except Exception as e:  # transport-level: the node may or may not have the tx
            raise BroadcastUncertainError(str(e)[:160]) from e
        return sent

    async def send(self, to: str, data: bytes, on_signed: OnSigned) -> SentTx:
        gas = await self._gas(to, data)
        max_fee, priority = await self._fees()
        lock = self._redis.lock(
            f"agentrail:facilitator:txlock:{self._chain_id}:{self.address}",
            timeout=LOCK_TIMEOUT_S,
            blocking_timeout=LOCK_WAIT_S,
        )
        async with lock:
            nonce = await self._rpc.transaction_count(self.address, "pending")
            raw, sent = self._sign(
                self._tx(to, data, gas=gas, nonce=nonce, max_fee=max_fee, priority=priority)
            )
            await on_signed(sent)
            return await self._broadcast(raw, sent)

    async def replace(
        self, to: str, data: bytes, *, nonce: int, prev_max_fee: int, prev_priority: int, on_signed: OnSigned
    ) -> SentTx:
        """Same nonce, both fees bumped (at least +12.5%, and at least the current market fees)."""
        gas = await self._gas(to, data, "latest")  # in pending state the replaced tx has already run
        max_fee, priority = await self._fees()
        priority = max(priority, bump(prev_priority))
        max_fee = max(max_fee, bump(prev_max_fee), priority)
        raw, sent = self._sign(self._tx(to, data, gas=gas, nonce=nonce, max_fee=max_fee, priority=priority))
        await on_signed(sent)
        return await self._broadcast(raw, sent)

    def _tx(
        self, to: str, data: bytes, *, gas: int, nonce: int, max_fee: int, priority: int
    ) -> dict[str, Any]:
        return {
            "type": 2,
            "chainId": self._chain_id,
            "nonce": nonce,
            "to": to,
            "value": 0,
            "data": data,
            "gas": gas,
            "maxFeePerGas": max_fee,
            "maxPriorityFeePerGas": priority,
        }
