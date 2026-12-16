"""Cross-language intent-hash vectors (ADR-043): the console recomputes `intentHash` from the fields it shows the
owner and signs only on a match, so the SDK's `approvalIntentHash` must agree with `intent_hash` byte for byte.

`WRITE_VECTORS=1 uv run pytest services/api/tests/test_intent_vectors.py` rewrites the file from CASES; the SDK's
vitest (`packages/sdk/test/approvals.test.ts`) reads the same file.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Final

from agentrail_api.approvals import intent_hash

VECTORS: Final = (
    Path(__file__).resolve().parents[3] / "packages/contracts/test/vectors/approval_intent_vectors.json"
)
_BASE: Final = {
    "id": "0123456789abcdef0123456789abcdef",
    "account": "0x1111111111111111111111111111111111111111",
    "signer": "0x2222222222222222222222222222222222222222",
    "url": "http://127.0.0.1:18000/v1/chain/block",
    "payTo": "0x00000000000000000000000000000000005e7A5a",
    "asset": "0x036CbD53842c5426634e7929541eC2318f3dCF7e",
    "network": "eip155:84532",
    "amount": "1000",
}
CASES: Final = [
    ("plain", {}),
    ("mixed_case_addresses", {"account": "0xAbCdEf0123456789aBcDeF0123456789AbCdEf01", "signer": "0xFFFF" + "ee" * 18}),
    ("large_amount", {"amount": "115792089237316195423570985008687907853269984665640564039457584007913129639935"}),
    ("quotes_and_backslash_in_url", {"url": 'http://h/q?a="b"&c=\\d'}),
    ("non_ascii_url", {"url": "http://h/café/日本/\U0001f600"}),
    ("control_and_del_in_url", {"url": "http://h/a\tb\nc\x7fd\x01"}),
]


def _hash(fields: dict[str, str]) -> str:
    return intent_hash(
        ident=fields["id"],
        account=fields["account"],
        signer=fields["signer"],
        url=fields["url"],
        pay_to=fields["payTo"],
        asset=fields["asset"],
        network=fields["network"],
        amount=int(fields["amount"]),
    )


def _cases() -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for name, override in CASES:
        fields = _BASE | override
        out.append({"name": name, "fields": fields, "intentHash": _hash(fields)})
    return out


def test_vectors_match_python() -> None:
    expected = {
        "_comment": "intent_hash vectors from services/api/tests/test_intent_vectors.py (WRITE_VECTORS=1)",
        "cases": _cases(),
    }
    if os.environ.get("WRITE_VECTORS") == "1":
        VECTORS.write_text(json.dumps(expected, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    assert json.loads(VECTORS.read_text(encoding="utf-8")) == expected
