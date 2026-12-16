"""Python UserOps agree with the SDK and EntryPoint v0.7 (vectors in sdk_hashes.json)."""

from __future__ import annotations

import json
from pathlib import Path

from eth_account import Account
from eth_account.messages import encode_defunct

from agentrail_shared.evm import abi_decode, hex_to_bytes, to_hex
from agentrail_shared.userop import (
    EXECUTE_USER_OP_SELECTOR,
    MODE_BATCH,
    MODE_SINGLE,
    Call,
    UserOp,
    dummy_session_signature,
    execute_call_data,
    session_call_data,
    session_signature,
    user_op_hash,
)

VECTORS = Path(__file__).resolve().parents[3] / "packages/contracts/test/vectors/sdk_hashes.json"
A = "0x" + "aa" * 20
B = "0x" + "bb" * 20

# the SDK's vectorOp (packages/sdk/test/sdk.test.ts)
VECTOR_OP = UserOp(
    sender="0x1111111111111111111111111111111111111111",
    nonce=7,
    factory="0x2222222222222222222222222222222222222222",
    factory_data=bytes.fromhex("deadbeef"),
    call_data=bytes.fromhex("cafebabe"),
    call_gas_limit=300_000,
    verification_gas_limit=400_000,
    pre_verification_gas=60_000,
    max_fee_per_gas=3_000_000_000,
    max_priority_fee_per_gas=1_000_000_000,
    paymaster="0x3333333333333333333333333333333333333333",
    paymaster_verification_gas_limit=150_000,
    paymaster_post_op_gas_limit=80_000,
)


def test_user_op_hash_matches_sdk_and_entrypoint() -> None:
    v = json.loads(VECTORS.read_text())
    op = VECTOR_OP.with_(paymaster_data=hex_to_bytes(v["paymasterData"]))
    assert to_hex(user_op_hash(op, v["chainId"], v["entryPoint"])) == v["userOpHash"]


def test_hash_binds_every_field() -> None:
    h = user_op_hash(VECTOR_OP, 84532)
    changes: list[dict[str, object]] = [
        {"nonce": 8},
        {"call_data": b"\x00"},
        {"call_gas_limit": 1},
        {"verification_gas_limit": 1},
        {"pre_verification_gas": 1},
        {"max_fee_per_gas": 1},
        {"max_priority_fee_per_gas": 1},
        {"factory": None},
        {"paymaster": None},
        {"paymaster_data": b"\x01"},
    ]
    for change in changes:
        assert user_op_hash(VECTOR_OP.with_(**change), 84532) != h, change
    assert user_op_hash(VECTOR_OP, 1) != h
    assert user_op_hash(VECTOR_OP, 84532, A) != h
    assert user_op_hash(VECTOR_OP.with_(signature=b"\x01"), 84532) == h  # signature is not hashed


def test_execute_single_and_batch() -> None:
    single = execute_call_data([Call(A, b"\xab\xcd")])
    mode, data = abi_decode(["bytes32", "bytes"], single[4:])
    assert mode == MODE_SINGLE
    assert data == hex_to_bytes(A) + bytes(32) + b"\xab\xcd"
    batch = execute_call_data([Call(A, b"\x01"), Call(B, b"\x02\x03")])
    mode, data = abi_decode(["bytes32", "bytes"], batch[4:])
    assert mode == MODE_BATCH
    (execs,) = abi_decode(["(address,uint256,bytes)[]"], data)
    assert [(e[0].lower(), e[1], e[2]) for e in execs] == [(A, 0, b"\x01"), (B, 0, b"\x02\x03")]
    assert session_call_data([Call(A, b"")])[:4] == EXECUTE_USER_OP_SELECTOR


def test_session_signature_layout() -> None:
    key = bytes.fromhex("0a" * 32)
    h = user_op_hash(VECTOR_OP, 84532)
    sig = session_signature(A, key, h)
    assert len(sig) == 105
    assert sig[:20] == hex_to_bytes(A)
    assert to_hex(sig[20:40]).lower() == Account.from_key(key).address.lower()
    assert Account.recover_message(encode_defunct(primitive=h), signature=sig[40:]).lower() == (
        Account.from_key(key).address.lower()
    )
    assert len(dummy_session_signature(A, B)) == 105
