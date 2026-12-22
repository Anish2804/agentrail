"""Chain side of the Phase 8b gate (scripts/e2e-console-data.sh), driven by apps/web/e2e/data.e2e.mjs.

One command per line on stdin, one JSON answer per line on stdout. Acts on a private Anvil fork through the
real contracts, and answers "what is true" from contract reads only, never from the index.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import secrets
import signal
import sys
from pathlib import Path
from typing import Any

from live_gate import CHAIN, ENTRY_POINT, PRICE, WRONG, Gate

from agentrail_shared.compute import (
    Quote,
    SignedQuote,
    challenge_data,
    create_job_data,
    finalize_data,
    quote_digest,
    reclaim_data,
    sign_digest,
)
from agentrail_shared.evm import abi_decode, encode_call, hex_to_bytes, keccak, to_hex
from agentrail_shared.userop import Call, UserOp, session_call_data, session_signature, user_op_hash
from agentrail_worker.tx import TxSender

CAP = 1_000_000
OP = "(address,uint256,bytes,bytes,bytes32,uint256,bytes32,bytes,bytes)"


class Scene:
    def __init__(self, gate: Gate, hook: str) -> None:
        self.g, self.hook = gate, hook
        self.account = gate.env["PHASE6_ACCOUNT"]
        self.usdc = gate.env["PHASE6_USDC"]
        self.deployer = gate.sender(os.environ["ANVIL_DEPLOYER_PRIVATE_KEY"])
        self.jobs: dict[str, int] = {}
        self.buyer: TxSender

    async def read(self, to: str, sig: str, args: list[Any], out: list[str]) -> tuple[Any, ...]:
        types = sig[sig.index("(") + 1 : -1]
        raw = await self.g.rpc.call(to, encode_call(sig, types.split(",") if types else [], args))
        return abi_decode(out, raw)

    async def cap(self) -> None:
        """Install the SpendGuard hook with a cap (EntryPoint-only; the owner path has its own gate)."""
        init = encode_call("x(address[],uint128[])", ["address[]", "uint128[]"], [[self.usdc], [CAP]])[4:]
        data = encode_call(
            "installModule(uint256,address,bytes)", ["uint256", "address", "bytes"], [4, self.hook, init]
        )
        rpc = self.g.rpc
        await rpc.request("anvil_setBalance", [ENTRY_POINT, hex(10**24)])
        await rpc.request("anvil_impersonateAccount", [ENTRY_POINT])
        tx = {"from": ENTRY_POINT, "to": self.account, "data": to_hex(data)}
        await rpc.request("eth_sendTransaction", [tx])
        await rpc.request("anvil_stopImpersonatingAccount", [ENTRY_POINT])

    async def agent_buys(self) -> int:
        """The agent's session key buys a job with one UserOp: counted by its session and by the cap."""
        g = self.g
        now = await g.chain.now()
        q = Quote(
            provider=g.env["PHASE6_PROVIDER"],
            buyer=self.account,
            model_id=to_hex(keccak(b"agentrail/reference-mlp@1")),
            input_hash=to_hex(keccak(b"scene")),
            price=PRICE,
            deadline=now + 3600,
            expiry=now + 100,
            nonce=secrets.randbits(256),
        )
        key = hex_to_bytes(g.env["PHASE6_WORKER_SIGNER_KEY"])
        sq = SignedQuote(quote=q, signature=to_hex(sign_digest(key, quote_digest(q, CHAIN, g.market))))
        pay = encode_call("transfer(address,uint256)", ["address", "uint256"], [g.market, PRICE])
        calls = [Call(self.usdc, pay), Call(g.market, create_job_data(sq))]
        (nonce,) = await self.read(ENTRY_POINT, "getNonce(address,uint192)", [self.account, 0], ["uint256"])
        op = UserOp(
            sender=self.account,
            nonce=nonce,
            call_data=session_call_data(calls),
            call_gas_limit=900_000,
            verification_gas_limit=600_000,
            pre_verification_gas=80_000,
            max_fee_per_gas=2 * 10**9,
            max_priority_fee_per_gas=10**9,
        )
        agent = hex_to_bytes(g.env["PHASE6_AGENT_KEY"])
        sig = session_signature(g.env["PHASE6_VALIDATOR"], agent, user_op_hash(op, CHAIN))
        packed = (
            op.sender,
            op.nonce,
            b"",
            op.call_data,
            op.verification_gas_limit.to_bytes(16) + op.call_gas_limit.to_bytes(16),
            op.pre_verification_gas,
            op.max_priority_fee_per_gas.to_bytes(16) + op.max_fee_per_gas.to_bytes(16),
            b"",
            sig,
        )
        data = encode_call(
            f"handleOps({OP}[],address)", [f"{OP}[]", "address"], [[packed], self.deployer.address]
        )
        job = await g.next_id()
        await self.deployer.send(ENTRY_POINT, data)
        if await g.next_id() != job + 1:
            raise SystemExit("console_scene: the agent's job was not created")
        return job

    async def setup(self) -> dict[str, Any]:
        g = self.g
        await g.start()
        await self.cap()
        self.buyer, griefer = [await g.fund(g.sender(secrets.token_bytes(32))) for _ in range(2)]
        keys = [secrets.token_bytes(32) for _ in range(2)]
        for k in keys:
            data = encode_call("setVerifier(address,bool)", ["address", "bool"], [g.sender(k).address, True])
            await self.deployer.send(g.market, data)
        slashed, finalized = [await g.create(self.buyer) for _ in range(2)]
        reclaimed = await g.create(self.buyer, ttl=60)
        await g.submit(slashed, WRONG)
        await g.submit(finalized)
        await griefer.send(g.market, challenge_data(slashed))
        await g.resolve(slashed, WRONG, keys)
        await g.provider.send(g.market, encode_call("setActive(bool)", ["bool"], [True]))
        await g.warp(301)
        await g.provider.send(g.market, finalize_data(finalized))
        await self.buyer.send(g.market, reclaim_data(reclaimed))
        created = await self.agent_buys()
        submitted, challenged = [await g.create(self.buyer) for _ in range(2)]
        await g.submit(submitted)
        await g.submit(challenged)
        await griefer.send(g.market, challenge_data(challenged))
        self.jobs = {
            "created": created,
            "submitted": submitted,
            "challenged": challenged,
            "finalized": finalized,
            "reclaimed": reclaimed,
            "slashed": slashed,
        }
        await g.synced()
        return {"marketplace": g.market, "account": self.account, "jobs": self.jobs, "price": PRICE}

    async def truth(self) -> dict[str, Any]:
        g, agent = self.g, self.g.env["PHASE6_AGENT"]
        ids = range(1, await g.next_id())
        jobs = {str(i): (await g.chain.job(i)).status.name.lower() for i in ids}
        two = ["uint256", "uint256"]
        window = "spentInWindow(address,address)"
        (balance,) = await self.read(self.usdc, "balanceOf(address)", [self.account], ["uint256"])
        (paused,) = await self.read(self.account, "isPaused()", [], ["bool"])
        cap = await self.read(self.hook, window, [self.account, self.usdc], two)
        session = await self.read(g.env["PHASE6_VALIDATOR"], window, [self.account, agent], two)
        provider = await g.chain.provider(g.env["PHASE6_PROVIDER"])
        return {
            "jobs": jobs,
            "balance": str(balance),
            "paused": paused,
            "capSpent": str(cap[0]),
            "sessionSpent": str(session[0]),
            "providerActive": provider.active,
            "provider": g.env["PHASE6_PROVIDER"],
        }

    async def run(self, cmd: str) -> dict[str, Any]:
        g = self.g
        out: dict[str, Any] = {}
        match cmd:
            case "setup":
                out = await self.setup()
            case "truth":
                await g.synced()
                out = await self.truth()
            case "buy":
                out = {"job": await g.create(self.buyer)}
            case "agent_buy":
                out = {"job": await self.agent_buys()}
            case "pause" | "unpause":
                await g.pause(self.account, cmd == "pause")
            case "finalize":
                await g.warp(301)
                r = await g.provider.send(g.market, finalize_data(self.jobs["submitted"]))
                out = {"tx": r.transaction_hash}
            case "reorg":  # drops the finalize transaction
                await g.rpc.request("anvil_reorg", [1, []])
            case "kill_indexer":
                await g.stop(signal.SIGKILL)
            case "start_indexer":
                await g.start()
                await g.synced()
            case _:
                raise SystemExit(f"console_scene: unknown command {cmd}")
        return out


async def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--rpc", required=True)
    p.add_argument("--api", required=True)
    p.add_argument("--env", required=True, type=Path)
    p.add_argument("--log", required=True)
    a = p.parse_args()
    env = dict(line.split("=", 1) for line in a.env.read_text().split())
    g = Gate(a, env)
    if await g.rpc.chain_id() != CHAIN:
        raise SystemExit("console_scene: local Anvil only")
    deployment = Path(__file__).parents[3] / "packages/contracts/deployments/31337.json"
    scene = Scene(g, json.loads(deployment.read_text())["spendGuardHook"])
    try:
        while line := await asyncio.to_thread(sys.stdin.readline):
            print(json.dumps(await scene.run(line.strip())), flush=True)
    finally:
        if g.proc is not None and g.proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                g.proc.kill()
            await g.proc.wait()
        await g.api.aclose()
        await g.rpc.aclose()


if __name__ == "__main__":
    asyncio.run(main())
