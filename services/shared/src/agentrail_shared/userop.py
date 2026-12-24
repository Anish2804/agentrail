"""ERC-4337 v0.7 UserOperations for AgentRail session keys (port of `@agentrail/sdk` userop/erc7579/session).

* `user_op_hash`: EntryPoint v0.7 `getUserOpHash`.
* `session_call_data`: `executeUserOp.selector || execute(mode, executionCalldata)` (ADR-026): single mode for
  one call, ERC-7579 batch (`abi.encode(Execution[])`) for several. Calls carry no value (refused by the
  session validator).
* `session_signature`: `validator (20) || signer (20) || EIP-191 signature over userOpHash (65)`.
* `BundlerClient`: the ERC-4337 JSON-RPC methods the agent needs (estimate, send, receipt).

Vectors: `packages/contracts/test/vectors/sdk_hashes.json` (same op as the SDK's vitest), asserted in tests.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Final

import httpx
from eth_account import Account
from eth_account.messages import encode_defunct

from agentrail_shared.evm import abi_encode, checksum, encode_call, hex_to_bytes, keccak, selector, to_hex

ENTRYPOINT_V07: Final = "0x0000000071727De22E5E9d8BAf0edAc6f37da032"
MODE_SINGLE: Final = bytes(32)
MODE_BATCH: Final = b"\x01" + bytes(31)
EXECUTE_USER_OP_SELECTOR: Final = selector(
    "executeUserOp((address,uint256,bytes,bytes,bytes32,uint256,bytes32,bytes,bytes),bytes32)"
)
U128: Final = (1 << 128) - 1


@dataclass(frozen=True)
class Call:
    to: str
    data: bytes


@dataclass(frozen=True)
class UserOp:
    """Unpacked v0.7 op (the bundler JSON-RPC shape)."""

    sender: str
    nonce: int
    call_data: bytes
    call_gas_limit: int
    verification_gas_limit: int
    pre_verification_gas: int
    max_fee_per_gas: int
    max_priority_fee_per_gas: int
    factory: str | None = None
    factory_data: bytes = b""
    paymaster: str | None = None
    paymaster_verification_gas_limit: int = 0
    paymaster_post_op_gas_limit: int = 0
    paymaster_data: bytes = b""
    signature: bytes = b""

    def with_(self, **changes: Any) -> UserOp:
        return replace(self, **changes)

    def to_rpc(self) -> dict[str, str]:
        out: dict[str, str] = {
            "sender": checksum(self.sender),
            "nonce": hex(self.nonce),
            "callData": to_hex(self.call_data),
            "callGasLimit": hex(self.call_gas_limit),
            "verificationGasLimit": hex(self.verification_gas_limit),
            "preVerificationGas": hex(self.pre_verification_gas),
            "maxFeePerGas": hex(self.max_fee_per_gas),
            "maxPriorityFeePerGas": hex(self.max_priority_fee_per_gas),
            "signature": to_hex(self.signature),
        }
        if self.factory is not None:
            out["factory"] = checksum(self.factory)
            out["factoryData"] = to_hex(self.factory_data)
        if self.paymaster is not None:
            out["paymaster"] = checksum(self.paymaster)
            out["paymasterVerificationGasLimit"] = hex(self.paymaster_verification_gas_limit)
            out["paymasterPostOpGasLimit"] = hex(self.paymaster_post_op_gas_limit)
            out["paymasterData"] = to_hex(self.paymaster_data)
        return out


def _u128(v: int) -> bytes:
    if not 0 <= v <= U128:
        raise ValueError(f"gas value out of uint128 range: {v}")
    return v.to_bytes(16, "big")


def init_code(op: UserOp) -> bytes:
    return b"" if op.factory is None else hex_to_bytes(op.factory) + op.factory_data


def paymaster_and_data(op: UserOp) -> bytes:
    if op.paymaster is None:
        return b""
    return (
        hex_to_bytes(op.paymaster)
        + _u128(op.paymaster_verification_gas_limit)
        + _u128(op.paymaster_post_op_gas_limit)
        + op.paymaster_data
    )


def user_op_hash(op: UserOp, chain_id: int, entry_point: str = ENTRYPOINT_V07) -> bytes:
    packed = abi_encode(
        ["address", "uint256", "bytes32", "bytes32", "bytes32", "uint256", "bytes32", "bytes32"],
        [
            op.sender,
            op.nonce,
            keccak(init_code(op)),
            keccak(op.call_data),
            _u128(op.verification_gas_limit) + _u128(op.call_gas_limit),
            op.pre_verification_gas,
            _u128(op.max_priority_fee_per_gas) + _u128(op.max_fee_per_gas),
            keccak(paymaster_and_data(op)),
        ],
    )
    return keccak(abi_encode(["bytes32", "address", "uint256"], [keccak(packed), entry_point, chain_id]))


def execute_call_data(calls: Sequence[Call]) -> bytes:
    """`AgentAccount.execute(mode, executionCalldata)`."""
    if not calls:
        raise ValueError("at least one call")
    if len(calls) == 1:
        c = calls[0]
        execution = hex_to_bytes(c.to) + bytes(32) + c.data
        mode = MODE_SINGLE
    else:
        execution = abi_encode(["(address,uint256,bytes)[]"], [[(c.to, 0, c.data) for c in calls]])
        mode = MODE_BATCH
    return encode_call("execute(bytes32,bytes)", ["bytes32", "bytes"], [mode, execution])


def session_call_data(calls: Sequence[Call]) -> bytes:
    return EXECUTE_USER_OP_SELECTOR + execute_call_data(calls)


def session_signature(validator: str, key: bytes, op_hash: bytes) -> bytes:
    """validator || signer || EIP-191(userOpHash). `key` is the session key (never logged)."""
    acct = Account.from_key(key)
    sig = Account.sign_message(encode_defunct(primitive=op_hash), key).signature
    return hex_to_bytes(validator) + hex_to_bytes(acct.address) + bytes(sig)


def dummy_session_signature(validator: str, signer: str) -> bytes:
    """Right-length signature for gas estimation (65 bytes, valid r/s shape, v = 27)."""
    return hex_to_bytes(validator) + hex_to_bytes(signer) + b"\x01" * 32 + b"\x01" * 32 + b"\x1b"


class BundlerError(Exception):
    def __init__(self, code: int, message: str, data: object = None) -> None:
        super().__init__(f"bundler error {code}: {message}")
        self.code = code
        self.message = message
        self.data = data


@dataclass(frozen=True)
class GasEstimate:
    pre_verification_gas: int
    verification_gas_limit: int
    call_gas_limit: int


@dataclass(frozen=True)
class OpReceipt:
    success: bool
    tx_hash: str
    reason: str | None


class BundlerClient:
    def __init__(
        self,
        url: str,
        *,
        entry_point: str = ENTRYPOINT_V07,
        timeout: float = 15.0,
        gateway_key: str | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        """`gateway_key`: for a bundler behind the hosted gateway (ADR-063)."""
        self._url = url
        self._headers = {"X-AgentRail-Key": gateway_key} if gateway_key else {}
        self.entry_point = entry_point
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._id = 0

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _request(self, method: str, params: Sequence[object]) -> Any:
        self._id += 1
        res = await self._client.post(
            self._url,
            json={"jsonrpc": "2.0", "id": self._id, "method": method, "params": list(params)},
            headers=self._headers,
        )
        res.raise_for_status()
        body = res.json()
        if "error" in body:
            e = body["error"]
            raise BundlerError(int(e.get("code", -1)), str(e.get("message", "")), e.get("data"))
        return body["result"]

    async def estimate(self, op: UserOp) -> GasEstimate:
        r: Mapping[str, str] = await self._request(
            "eth_estimateUserOperationGas", [op.to_rpc(), checksum(self.entry_point)]
        )
        return GasEstimate(
            pre_verification_gas=int(r["preVerificationGas"], 16),
            verification_gas_limit=int(r["verificationGasLimit"], 16),
            call_gas_limit=int(r["callGasLimit"], 16),
        )

    async def send(self, op: UserOp) -> bytes:
        h: str = await self._request("eth_sendUserOperation", [op.to_rpc(), checksum(self.entry_point)])
        return hex_to_bytes(h)

    async def receipt(self, op_hash: bytes) -> OpReceipt | None:
        r = await self._request("eth_getUserOperationReceipt", [to_hex(op_hash)])
        if r is None:
            return None
        return OpReceipt(
            success=bool(r["success"]), tx_hash=str(r["receipt"]["transactionHash"]), reason=r.get("reason")
        )

    async def wait(self, op_hash: bytes, *, timeout_s: float = 60.0, poll_s: float = 0.5) -> OpReceipt:
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout_s
        while loop.time() < end:
            try:
                got = await self.receipt(op_hash)
            except (BundlerError, httpx.HTTPError):  # says nothing about the op, which is already sent
                got = None
            if got is not None:
                return got
            await asyncio.sleep(poll_s)
        raise TimeoutError(f"no receipt for user operation {to_hex(op_hash)} after {timeout_s}s")
