"""Sign an x402 `exact` payment from the command line, so the 402 flow can be driven with curl.

    curl -si $URL                                   # -> 402, PAYMENT-REQUIRED: <b64>
    python -m agentrail_shared.x402.cli pay --required <b64> --rpc $RPC --account $ACCOUNT \
        --validator $SESSION_VALIDATOR --slot 0    # -> prints the PAYMENT-SIGNATURE value
    curl -si $URL -H "PAYMENT-SIGNATURE: <value>"   # -> 200, PAYMENT-RESPONSE: <b64>

The session key comes from the environment (X402_SESSION_KEY), never from argv, and is never printed. The
ERC-3009 nonce is read from the validator (`x402Nonce`) for the chain's current UTC day, and the validity
window uses the chain's clock. Test-only options deliberately produce bad payments (`--sign-amount`,
`--accepted-amount`, `--expired`); the server and the chain must refuse them.

`decode` prints a PAYMENT-REQUIRED / PAYMENT-RESPONSE header as JSON.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import sys

from eth_account import Account

from agentrail_shared.evm import Rpc, abi_decode, checksum, encode_call
from agentrail_shared.x402.codec import encode_header
from agentrail_shared.x402.models import PaymentPayload, PaymentRequired
from agentrail_shared.x402.payer import Authorization, exact_payload, session_signature, utc_day


async def _pay(a: argparse.Namespace) -> str:
    key_hex = os.environ.get("X402_SESSION_KEY", "")
    if not key_hex.startswith("0x") or len(key_hex) != 66:  # noqa: PLR2004
        raise SystemExit("X402_SESSION_KEY must hold the agent's 0x-prefixed session key")

    key = bytes.fromhex(key_hex[2:])
    signer = Account.from_key(key).address
    required = PaymentRequired.model_validate(json.loads(base64.b64decode(a.required)))
    req = next((r for r in required.accepts if r.scheme == "exact"), None)
    if req is None:
        raise SystemExit("no `exact` requirement offered")
    account, validator = checksum(a.account), checksum(a.validator)
    rpc = Rpc(a.rpc)
    try:
        chain_id = await rpc.chain_id()
        if f"eip155:{chain_id}" != req.network:
            raise SystemExit(f"RPC is chain {chain_id}, requirement is {req.network}")
        now = int((await rpc.latest_block())["timestamp"], 16)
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
    accepted = req
    if a.accepted_amount is not None:
        accepted = req.model_copy(update={"amount": str(a.accepted_amount)})
    payload = PaymentPayload(
        x402Version=2,
        resource=required.resource,
        accepted=accepted,
        payload=exact_payload(auth, sig).wire(),
    )
    return encode_header(payload)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="agentrail-x402")
    sub = p.add_subparsers(dest="cmd", required=True)
    pay = sub.add_parser("pay", help="sign a payment for a PAYMENT-REQUIRED header (session key, ERC-1271)")
    pay.add_argument("--required", required=True, help="PAYMENT-REQUIRED header value (base64)")
    pay.add_argument("--rpc", required=True)
    pay.add_argument("--account", required=True, help="the paying AgentRail smart account")
    pay.add_argument("--validator", required=True, help="SessionKeyValidator address")
    pay.add_argument("--slot", type=int, required=True, help="today's payment slot (< maxTxPerDay)")
    pay.add_argument("--sign-amount", type=int, help="TEST: sign this amount instead of the price")
    pay.add_argument("--accepted-amount", type=int, help="TEST: claim this amount in `accepted`")
    pay.add_argument("--expired", action="store_true", help="TEST: validBefore in the past")
    dec = sub.add_parser("decode", help="print a base64 x402 header as JSON")
    dec.add_argument("header")
    a = p.parse_args(argv)
    if a.cmd == "decode":
        print(json.dumps(json.loads(base64.b64decode(a.header)), indent=2))
        return
    sys.stdout.write(asyncio.run(_pay(a)) + "\n")


if __name__ == "__main__":
    main()
