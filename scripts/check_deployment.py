"""Is the code on-chain the code of this source tree?

    python -m scripts.check_deployment --rpc URL packages/contracts/deployments/<chainId>.json

Compares the runtime bytecode of every contract in a deployment file with the local forge build, byte by
byte, except the places the compiler lists for immutables. Those are printed for review (addresses the
constructor was given). Also follows the factory to the account implementation. Reads only; needs
`forge build` first.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agentrail_shared.evm import Rpc, hex_to_bytes, selector

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "packages/contracts/out"
CONTRACTS = {
    "factory": "AgentAccountFactory",
    "passkeyValidator": "PasskeyValidator",
    "sessionValidator": "SessionKeyValidator",
    "recoveryExecutor": "RecoveryExecutor",
    "spendGuardHook": "SpendGuardHook",
    "paymaster": "AgentPaymaster",
    "marketplace": "ComputeMarketplace",
}


@dataclass(frozen=True)
class Result:
    ok: bool
    detail: str


def compare(artifact: dict[str, Any], code: bytes) -> Result:
    deployed = artifact["deployedBytecode"]
    want, got = bytearray(hex_to_bytes(deployed["object"])), bytearray(code)
    if not got:
        return Result(False, "no code at this address")
    if len(want) != len(got):
        return Result(False, f"{len(got)} bytes on-chain, {len(want)} built")
    values: list[str] = []
    for places in deployed.get("immutableReferences", {}).values():
        found = {bytes(got[p["start"] : p["start"] + p["length"]]) for p in places}
        if len(found) != 1:
            return Result(False, "an immutable has different values in different places")
        values.append("0x" + found.pop().hex().lstrip("0"))
        for p in places:
            want[p["start"] : p["start"] + p["length"]] = got[p["start"] : p["start"] + p["length"]] = bytes(
                p["length"]
            )
    if want != got:
        at = next(i for i, (a, b) in enumerate(zip(want, got, strict=True)) if a != b)
        return Result(False, f"differs from byte {at}")
    return Result(True, f"{len(got)} bytes equal, immutables {' '.join(sorted(values)) or 'none'}")


def artifact(name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((OUT / f"{name}.sol" / f"{name}.json").read_text())
    return loaded


async def check(rpc: Rpc, dep: dict[str, Any]) -> bool:
    if await rpc.chain_id() != dep["chainId"]:
        raise SystemExit(f"check_deployment: the node is not on chain {dep['chainId']}")
    targets = [(k, c, dep.get(k)) for k, c in CONTRACTS.items()]
    raw = await rpc.call(dep["factory"], selector("accountImplementation()"))
    targets.insert(1, ("accountImplementation", "AgentAccount", "0x" + raw[-20:].hex() if raw else None))
    ok = True
    for key, name, address in targets:
        r = (
            compare(artifact(name), await rpc.get_code(address))
            if address
            else Result(False, "not in the deployment")
        )
        ok &= r.ok
        print(f"{key:<22} {'ok' if r.ok else 'FAIL':<4} {address or '-'}  {r.detail}")
    return ok


def main() -> None:
    p = argparse.ArgumentParser(description="Compare a deployment's bytecode with the local build")
    p.add_argument("deployment", type=Path)
    p.add_argument("--rpc", required=True)
    a = p.parse_args()

    async def run() -> bool:
        rpc = Rpc(a.rpc)
        try:
            return await check(rpc, json.loads(a.deployment.read_text()))
        finally:
            await rpc.aclose()

    if not asyncio.run(run()):
        raise SystemExit("check_deployment: the chain does not run this source tree")
    print("check_deployment: OK")


if __name__ == "__main__":
    main()
