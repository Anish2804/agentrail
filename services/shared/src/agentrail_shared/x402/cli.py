"""Sign an x402 `exact` payment from the command line, so the 402 flow can be driven with curl.

    curl -si $URL                                   # -> 402, PAYMENT-REQUIRED: <b64>
    python -m agentrail_shared.x402.cli pay --required <b64> --rpc $RPC --account $ACCOUNT \
        --validator $SESSION_VALIDATOR --slot 0    # -> prints the PAYMENT-SIGNATURE value
    curl -si $URL -H "PAYMENT-SIGNATURE: <value>"   # -> 200, PAYMENT-RESPONSE: <b64>

The session key comes from the environment (X402_SESSION_KEY), never from argv, and is never printed. The
ERC-3009 nonce is read from the validator (`x402Nonce`) for the chain's current UTC day, and the validity
window uses the chain's clock. Test-only options deliberately produce bad payments (`--sign-amount`,
`--accepted-amount`, `--expired`); the server and the chain must refuse them.

`pay --method permit2` pays from a plain EOA (key in X402_PAYER_KEY) through Permit2 and the canonical
x402ExactPermit2Proxy (the payer must have approved Permit2 on the token); the Permit2 nonce is random.

`decode` prints a PAYMENT-REQUIRED / PAYMENT-RESPONSE header as JSON.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import secrets
import sys

from eth_account import Account

from agentrail_shared import eip712
from agentrail_shared.evm import Rpc, abi_decode, checksum, encode_call
from agentrail_shared.x402.addresses import PERMIT2, X402_EXACT_PERMIT2_PROXY
from agentrail_shared.x402.codec import encode_header
from agentrail_shared.x402.models import (
    ExactPermit2Payload,
    PaymentPayload,
    PaymentRequired,
    PaymentRequirements,
)
from agentrail_shared.x402.payer import Authorization, exact_payload, session_signature, utc_day


def _key(env: str) -> bytes:
    key_hex = os.environ.get(env, "")
    if not key_hex.startswith("0x") or len(key_hex) != 66:  # noqa: PLR2004
        raise SystemExit(f"{env} must hold a 0x-prefixed 32-byte key")
    return bytes.fromhex(key_hex[2:])


def _requirement(required: PaymentRequired, method: str) -> PaymentRequirements:
    for r in required.accepts:
        if r.scheme == "exact" and (r.extra_str("assetTransferMethod") or "eip3009") == method:
            return r
    raise SystemExit(f"no `exact` / {method} requirement offered")


async def _chain(rpc: Rpc, req: PaymentRequirements) -> tuple[int, int]:
    chain_id = await rpc.chain_id()
    if f"eip155:{chain_id}" != req.network:
        raise SystemExit(f"RPC is chain {chain_id}, requirement is {req.network}")
    return chain_id, int((await rpc.latest_block())["timestamp"], 16)


async def _session_payload(a: argparse.Namespace, req: PaymentRequirements) -> dict[str, object]:
    if a.account is None or a.validator is None or a.slot is None:
        raise SystemExit("--account, --validator and --slot are required for eip3009 session payments")
    key = _key("X402_SESSION_KEY")
    signer = Account.from_key(key).address
    account, validator = checksum(a.account), checksum(a.validator)
    rpc = Rpc(a.rpc)
    try:
        chain_id, now = await _chain(rpc, req)
        (nonce,) = abi_decode(
            ["bytes32"],
            await rpc.call(
                validator,
                encode_call(
                    "x402Nonce(address,address,uint256,uint256)",
                    ["address", "address", "uint256", "uint256"],
                    [account, signer, utc_day(now), a.slot],
                ),
            ),
        )
        (domain,) = abi_decode(
            ["bytes32"], await rpc.call(req.asset, encode_call("DOMAIN_SEPARATOR()", [], []))
        )
    finally:
        await rpc.aclose()
    value = a.sign_amount if a.sign_amount is not None else req.amount_int
    valid_before = now - 1 if a.expired else now + req.max_timeout_seconds
    auth = Authorization(account, checksum(req.pay_to), value, now - 60, valid_before, bytes(nonce))
    sig = session_signature(
        chain_id=chain_id,
        validator=validator,
        session_key=key,
        auth=auth,
        slot=a.slot,
        token_domain_separator=bytes(domain),
    )
    return exact_payload(auth, sig).wire()


async def _permit2_payload(a: argparse.Namespace, req: PaymentRequirements) -> dict[str, object]:
    key = _key("X402_PAYER_KEY")
    payer = Account.from_key(key)
    rpc = Rpc(a.rpc)
    try:
        chain_id, now = await _chain(rpc, req)
    finally:
        await rpc.aclose()
    amount = a.sign_amount if a.sign_amount is not None else req.amount_int
    nonce = secrets.randbits(256)
    deadline = now - 1 if a.expired else now + req.max_timeout_seconds
    to, valid_after = checksum(req.pay_to), now - 60
    digest = eip712.permit2_witness_hash(
        chain_id=chain_id,
        permit2=PERMIT2,
        token=req.asset,
        amount=amount,
        spender=X402_EXACT_PERMIT2_PROXY,
        nonce=nonce,
        deadline=deadline,
        to=to,
        valid_after=valid_after,
    )
    signed = Account.unsafe_sign_hash(digest, key)
    sig = int(signed.r).to_bytes(32) + int(signed.s).to_bytes(32) + bytes([int(signed.v)])
    return ExactPermit2Payload.model_validate(
        {
            "signature": "0x" + sig.hex(),
            "permit2Authorization": {
                "permitted": {"token": checksum(req.asset), "amount": str(amount)},
                "from": payer.address,
                "spender": X402_EXACT_PERMIT2_PROXY,
                "nonce": str(nonce),
                "deadline": str(deadline),
                "witness": {"to": to, "validAfter": str(valid_after)},
            },
        }
    ).wire()


async def _pay(a: argparse.Namespace) -> str:
    required = PaymentRequired.model_validate(json.loads(base64.b64decode(a.required)))
    req = _requirement(required, a.method)
    inner = await (_permit2_payload(a, req) if a.method == "permit2" else _session_payload(a, req))
    accepted = req
    if a.accepted_amount is not None:
        accepted = req.model_copy(update={"amount": str(a.accepted_amount)})
    payload = PaymentPayload(x402Version=2, resource=required.resource, accepted=accepted, payload=inner)
    return encode_header(payload)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="agentrail-x402")
    sub = p.add_subparsers(dest="cmd", required=True)
    pay = sub.add_parser("pay", help="sign a payment for a PAYMENT-REQUIRED header")
    pay.add_argument("--required", required=True, help="PAYMENT-REQUIRED header value (base64)")
    pay.add_argument("--rpc", required=True)
    pay.add_argument("--method", choices=["eip3009", "permit2"], default="eip3009")
    pay.add_argument("--account", help="eip3009: the paying AgentRail smart account")
    pay.add_argument("--validator", help="eip3009: SessionKeyValidator address")
    pay.add_argument("--slot", type=int, help="eip3009: today's payment slot (< maxTxPerDay)")
    pay.add_argument("--sign-amount", type=int, help="TEST: sign this amount instead of the price")
    pay.add_argument("--accepted-amount", type=int, help="TEST: claim this amount in `accepted`")
    pay.add_argument("--expired", action="store_true", help="TEST: validity already over")
    dec = sub.add_parser("decode", help="print a base64 x402 header as JSON")
    dec.add_argument("header")
    a = p.parse_args(argv)
    if a.cmd == "decode":
        print(json.dumps(json.loads(base64.b64decode(a.header)), indent=2))
        return
    sys.stdout.write(asyncio.run(_pay(a)) + "\n")


if __name__ == "__main__":
    main()
