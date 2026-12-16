"""Serial EIP-1559 transaction sender for the worker's relayer key (submitReceipt, finalize).

One in-flight transaction at a time per process (an asyncio lock around nonce, sign, send and wait), nonce
from the pending count. Run one relayer key per worker process.
"""

from __future__ import annotations

import asyncio
from typing import Final

from eth_account import Account

from agentrail_shared.evm import Receipt, Rpc, RpcError, checksum, to_hex

GAS_HEADROOM_PCT: Final = 130


class TxError(Exception):
    def __init__(self, message: str, revert_data: bytes | None = None) -> None:
        super().__init__(message)
        self.revert_data = revert_data


class TxSender:
    def __init__(self, rpc: Rpc, key: bytes, chain_id: int, *, timeout_s: float = 60.0) -> None:
        self._rpc = rpc
        self._key = key
        self._chain_id = chain_id
        self._timeout_s = timeout_s
        self._lock = asyncio.Lock()
        self.address: str = checksum(Account.from_key(key).address)

    async def send(self, to: str, data: bytes) -> Receipt:
        """Send and wait for the receipt; raises TxError on a revert (in estimation or on-chain)."""
        async with self._lock:
            tx = {"from": self.address, "to": checksum(to), "data": to_hex(data)}
            try:
                gas = await self._rpc.estimate_gas(tx)
            except RpcError as e:
                raise TxError(f"estimation reverted: {e.message}", e.revert_data) from e
            block = await self._rpc.latest_block()
            base = int(block["baseFeePerGas"], 16)
            tip = await self._rpc.max_priority_fee()
            signed = Account.sign_transaction(
                {
                    "chainId": self._chain_id,
                    "nonce": await self._rpc.transaction_count(self.address),
                    "to": checksum(to),
                    "data": data,
                    "value": 0,
                    "gas": gas * GAS_HEADROOM_PCT // 100,
                    "maxPriorityFeePerGas": tip,
                    "maxFeePerGas": base * 2 + tip,
                    "type": 2,
                },
                self._key,
            )
            tx_hash = await self._rpc.send_raw_transaction(bytes(signed.raw_transaction))
            receipt = await self._wait(tx_hash)
            if receipt.status != 1:
                raise TxError(f"transaction {tx_hash} reverted")
            return receipt

    async def _wait(self, tx_hash: str) -> Receipt:
        loop = asyncio.get_running_loop()
        end = loop.time() + self._timeout_s
        while loop.time() < end:
            r = await self._rpc.receipt(tx_hash)
            if r is not None:
                return r
            await asyncio.sleep(0.25)
        raise TxError(f"no receipt for {tx_hash} after {self._timeout_s}s")
