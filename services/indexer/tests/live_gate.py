"""Phase 8a gate driver (scripts/e2e-phase8.sh): the indexer process against real contracts and real reorgs.

Runs on a private Anvil forked from the local stack, so its reorgs touch nobody else and the index also covers
whatever earlier gates left on that chain. Everything the API says is compared with contract reads at the same
block; a stream client follows along with nothing but the documented rules.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime
import json
import os
import secrets
import signal
from pathlib import Path
from typing import Any

import httpx
from eth_account import Account

from agentrail_shared.compute import (
    MarketplaceReader,
    Quote,
    SignedQuote,
    Status,
    approve_data,
    attestation_digest,
    challenge_data,
    create_job_data,
    finalize_data,
    quote_digest,
    receipt_digest,
    reclaim_data,
    resolve_challenge_data,
    sign_digest,
    submit_receipt_data,
)
from agentrail_shared.evm import Rpc, abi_decode, encode_call, hex_to_bytes, keccak, to_hex
from agentrail_worker.tx import TxSender

CHAIN = 31337
PRICE = 250_000
MODEL = keccak(b"agentrail/gate")
RIGHT, WRONG = keccak(b"right"), keccak(b"wrong")
ENTRY_POINT = "0x0000000071727De22E5E9d8BAf0edAc6f37da032"


class Gate:
    def __init__(self, a: argparse.Namespace, env: dict[str, str]) -> None:
        self.rpc = Rpc(a.rpc)
        self.api = httpx.AsyncClient(base_url=a.api, timeout=10)
        self.env, self.log = env, a.log
        self.market = env["PHASE6_MARKETPLACE"]
        self.chain = MarketplaceReader(self.rpc, self.market)
        self.provider = self.sender(env["PHASE6_PROVIDER_KEY"])
        self.steps: list[dict[str, Any]] = []
        self.proc: asyncio.subprocess.Process | None = None
        self.mine: dict[int, dict[str, Any]] = {}  # the stream client's events
        self.position = 0
        self.rollbacks = 0

    def sender(self, key: str | bytes) -> TxSender:
        return TxSender(self.rpc, hex_to_bytes(key) if isinstance(key, str) else key, CHAIN)

    def check(self, name: str, ok: bool, detail: str) -> None:
        print(f"{name:<44} {'ok' if ok else 'FAIL':<4} {detail}", flush=True)
        self.steps.append({"name": name, "ok": ok, "detail": detail})

    # --------------------------------------------------------------- services

    async def start(self) -> None:
        with Path(self.log).open("ab") as log:
            self.proc = await asyncio.create_subprocess_exec(
                "agentrail-indexer", "run", stderr=log, stdout=log
            )
        for _ in range(100):
            with contextlib.suppress(httpx.TransportError):
                if (await self.api.get("/health")).status_code == 200:
                    return
            await asyncio.sleep(0.1)
        raise SystemExit("live_gate: indexer not healthy")

    async def stop(self, sig: signal.Signals) -> int:
        assert self.proc is not None
        self.proc.send_signal(sig)
        return await asyncio.wait_for(self.proc.wait(), 15)

    async def follow(self) -> None:
        """The client: keep events, drop those above `toBlock` on a rollback, reconnect with Last-Event-ID."""
        while True:
            with contextlib.suppress(httpx.TransportError):
                headers = {"last-event-id": str(self.position)}
                async with self.api.stream("GET", "/v1/stream", headers=headers, timeout=None) as r:
                    kind = ""
                    async for line in r.aiter_lines():
                        if line.startswith("id: "):
                            self.position = int(line[4:])
                        elif line.startswith("event: "):
                            kind = line[7:]
                        elif line.startswith("data: ") and kind != "tip":
                            d = json.loads(line[6:])
                            if kind == "event":
                                self.mine[d["seq"]] = d
                            else:
                                self.rollbacks += 1
                                self.mine = {k: e for k, e in self.mine.items() if e["block"] <= d["toBlock"]}
            await asyncio.sleep(0.1)

    async def synced(self, limit_s: float = 15) -> dict[str, Any]:
        """Wait until the index stands on the chain's latest block hash."""
        async with asyncio.timeout(limit_s):
            while True:
                head = await self.rpc.latest_block()
                r = await self.api.get("/v1/status")
                if r.status_code == 200 and r.json()["asOf"]["hash"] == head["hash"]:
                    body: dict[str, Any] = r.json()
                    return body
                await asyncio.sleep(0.05)

    # --------------------------------------------------------------- chain activity

    async def fund(self, who: TxSender) -> TxSender:
        deployer = self.sender(os.environ["ANVIL_DEPLOYER_PRIVATE_KEY"])
        await self.rpc.request("anvil_setBalance", [who.address, hex(10**20)])
        mint = encode_call("mint(address,uint256)", ["address", "uint256"], [who.address, 10**9])
        await deployer.send(self.env["PHASE6_USDC"], mint)
        await who.send(self.env["PHASE6_USDC"], approve_data(self.market, 10**9))
        return who

    async def create(self, buyer: TxSender, ttl: int = 3600) -> int:
        now = await self.chain.now()
        q = Quote(
            provider=self.env["PHASE6_PROVIDER"],
            buyer=buyer.address,
            model_id=to_hex(MODEL),
            input_hash=to_hex(keccak(b"in")),
            price=PRICE,
            deadline=now + ttl,
            expiry=now + 100,
            nonce=secrets.randbits(256),
        )
        key = hex_to_bytes(self.env["PHASE6_WORKER_SIGNER_KEY"])
        sig = to_hex(sign_digest(key, quote_digest(q, CHAIN, self.market)))
        job_id = await self.next_id()
        await buyer.send(self.market, create_job_data(SignedQuote(quote=q, signature=sig)))
        return job_id

    async def submit(self, job_id: int, output: bytes = RIGHT) -> None:
        job = await self.chain.job(job_id)
        d = receipt_digest(job_id, MODEL, job.input_hash, output, chain_id=CHAIN, marketplace=self.market)
        sig = sign_digest(hex_to_bytes(self.env["PHASE6_WORKER_SIGNER_KEY"]), d)
        await self.provider.send(self.market, submit_receipt_data(job_id, output, sig))

    async def resolve(self, job_id: int, receipt: bytes, verifiers: list[bytes]) -> None:
        d = attestation_digest(job_id, receipt, RIGHT, chain_id=CHAIN, marketplace=self.market)
        signed = sorted((str(Account.from_key(k).address), sign_digest(k, d)) for k in verifiers)
        signed.sort(key=lambda s: int(s[0], 16))
        data = resolve_challenge_data(job_id, RIGHT, [a for a, _ in signed], [s for _, s in signed])
        await self.provider.send(self.market, data)

    async def next_id(self) -> int:
        return int.from_bytes(await self.rpc.call(self.market, encode_call("nextJobId()", [], [])))

    async def warp(self, seconds: int) -> None:
        await self.rpc.request("evm_increaseTime", [seconds])
        await self.rpc.request("evm_mine")

    async def pause(self, account: str, on: bool) -> None:
        """setPaused is EntryPoint-only; the owner passkey path is covered by the Phase 2 gate."""
        await self.rpc.request("anvil_setBalance", [ENTRY_POINT, hex(10**24)])
        await self.rpc.request("anvil_impersonateAccount", [ENTRY_POINT])
        data = to_hex(encode_call("setPaused(bool)", ["bool"], [on]))
        await self.rpc.request("eth_sendTransaction", [{"from": ENTRY_POINT, "to": account, "data": data}])
        await self.rpc.request("anvil_stopImpersonatingAccount", [ENTRY_POINT])

    # --------------------------------------------------------------- comparison

    async def all_of(self, path: str, key: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        sep = "&" if "?" in path else "?"
        while True:
            before = f"&before={out[-1]['seq']}" if out else ""
            page = (await self.api.get(f"{path}{sep}limit=200{before}")).json()[key]
            out += page
            if len(page) < 200:
                return out

    async def differences(self) -> tuple[list[str], str]:
        """Compare every job, provider, account and session in the index with the contracts."""
        bad: list[str] = []
        jobs = {int(j["jobId"]): j for j in await self.all_of(f"/v1/jobs?marketplace={self.market}", "jobs")}
        count = await self.next_id() - 1
        if set(jobs) != set(range(1, count + 1)):
            bad.append(f"job ids {sorted(jobs)} of {count}")
        for i, j in jobs.items():
            c = await self.chain.job(i)
            want = (
                c.status.name.lower(),
                c.buyer.lower(),
                c.provider.lower(),
                str(c.price),
                str(c.collateral),
            )
            got = (j["status"], j["buyer"].lower(), j["provider"].lower(), j["price"], j["collateral"])
            if want != got or (c.output_hash != bytes(32) and j["outputHash"] != to_hex(c.output_hash)):
                bad.append(f"job {i}: index {got}, chain {want}")
        providers = (await self.api.get("/v1/providers")).json()["providers"]
        ours = [p for p in providers if p["marketplace"].lower() == self.market.lower()]
        for p in ours:
            on = await self.chain.provider(p["provider"])
            if (p["active"], p["signer"].lower()) != (on.active, on.signer.lower()):
                bad.append(f"provider {p['provider']}")
        accounts = await self.all_of("/v1/accounts", "accounts")
        sessions = 0
        for a in accounts:
            raw = await self.rpc.call(a["account"], encode_call("isPaused()", [], []))
            if a["paused"] != abi_decode(["bool"], raw)[0]:
                bad.append(f"account {a['account']} paused")
            for s in (await self.api.get(f"/v1/accounts/{a['account']}")).json()["sessions"]:
                sessions += 1
                q = encode_call(
                    "isSessionActive(address,address)", ["address", "address"], [a["account"], s["signer"]]
                )
                live = bool(abi_decode(["bool"], await self.rpc.call(s["validator"], q))[0])
                if live != (s["state"] != "revoked"):  # the contract's view ignores time and pause
                    bad.append(f"session {a['account']}/{s['signer']}: index {s['state']}, chain {live}")
        return bad, f"{len(jobs)} jobs, {len(ours)} providers, {len(accounts)} accounts, {sessions} sessions"

    async def compare(self, name: str) -> None:
        await self.synced()
        bad, what = await self.differences()
        self.check(name, not bad, "; ".join(bad[:3]) or f"{what} equal the contracts")

    async def compare_stream(self, name: str) -> None:
        await self.synced()
        want = {e["seq"]: e for e in await self.all_of("/v1/events", "events")}
        for _ in range(50):
            if self.mine == want:
                break
            await asyncio.sleep(0.1)
        self.check(
            name, self.mine == want, f"{len(self.mine)} events, {self.rollbacks} rollbacks, index {len(want)}"
        )

    async def status_of(self, job_id: int) -> tuple[str, str]:
        r = (await self.api.get(f"/v1/jobs/{self.market}/{job_id}")).json()
        return r["status"], (await self.chain.job(job_id)).status.name.lower()

    # --------------------------------------------------------------- the gate

    async def run(self) -> None:  # noqa: PLR0915  (one linear scenario)
        await self.start()
        client = asyncio.create_task(self.follow())
        st = await self.synced()
        self.check(
            "catches_up_with_existing_history",
            st["lag"] == 0,
            f"blocks {st['startBlock']}..{st['asOf']['block']}, cursor {st['cursor']}",
        )
        await self.compare("history_equals_contracts")

        buyer, griefer = [await self.fund(self.sender(secrets.token_bytes(32))) for _ in range(2)]
        keys = [secrets.token_bytes(32) for _ in range(2)]
        deployer = self.sender(os.environ["ANVIL_DEPLOYER_PRIVATE_KEY"])
        for k in keys:
            who = str(Account.from_key(k).address)
            data = encode_call("setVerifier(address,bool)", ["address", "bool"], [who, True])
            await deployer.send(self.market, data)
        paid, cheated, defended = [await self.create(buyer) for _ in range(3)]
        late = await self.create(buyer, ttl=60)
        await self.submit(paid)
        await self.submit(cheated, WRONG)
        await self.submit(defended)
        for j in (cheated, defended):
            await griefer.send(self.market, challenge_data(j))
        await self.resolve(cheated, WRONG, keys)
        await self.resolve(defended, RIGHT, keys)
        await self.provider.send(self.market, encode_call("setActive(bool)", ["bool"], [True]))
        await self.warp(301)
        await self.provider.send(self.market, finalize_data(paid))
        await buyer.send(self.market, reclaim_data(late))
        open_, waiting, disputed = [await self.create(buyer) for _ in range(3)]
        await self.submit(waiting)
        await self.submit(disputed)
        await griefer.send(self.market, challenge_data(disputed))
        account = self.env["PHASE6_ACCOUNT"]
        await self.pause(account, True)
        await self.synced()
        got = {
            j: (await self.status_of(j))[0] for j in (open_, waiting, paid, late, disputed, cheated, defended)
        }
        want = ["created", "submitted", "finalized", "reclaimed", "challenged", "slashed", "finalized"]
        self.check("every_job_status_reached", list(got.values()) == want, ", ".join(got.values()))
        a = (await self.api.get(f"/v1/accounts/{account}")).json()
        states = [s["state"] for s in a["sessions"]]
        self.check("kill_switch_visible", a["paused"] and states == ["suspended"], f"sessions {states}")
        await self.compare("new_activity_equals_contracts")
        await self.compare_stream("stream_client_equals_index")

        await self.pause(account, False)
        await self.warp(301)
        await self.provider.send(self.market, finalize_data(waiting))
        await self.synced()
        before = await self.status_of(waiting)
        await self.rpc.request("anvil_reorg", [3, []])
        await self.synced()
        after = await self.status_of(waiting)
        self.check(
            "reorg_undoes_a_finalized_job",
            before == ("finalized", "finalized") and after == ("submitted", "submitted"),
            f"job {waiting}: index and chain {before[0]} -> {after[0]}",
        )
        last = (await self.api.get("/v1/status")).json()["lastRollback"]
        self.check(
            "rollback_is_reported",
            last is not None and last["reason"] == "reorg" and last["fromBlock"] - last["toBlock"] == 3,
            json.dumps(last),
        )
        await self.compare("after_reorg_equals_contracts")
        await self.rpc.request("anvil_rollback", [2])
        await self.create(buyer)  # one block shorter than the indexed chain, with another block on top
        await self.compare("shorter_chain_equals_contracts")
        await self.compare_stream("stream_client_equals_index_after_reorgs")

        await self.stop(signal.SIGKILL)
        if (await self.chain.job(waiting)).status is not Status.SUBMITTED:
            raise SystemExit("live_gate: unexpected job state")
        await self.warp(301)
        await self.provider.send(self.market, finalize_data(waiting))
        await self.create(buyer)
        await self.rpc.request("anvil_reorg", [8, []])
        await self.create(buyer)
        await self.start()
        await self.compare("killed_and_restarted_after_a_reorg")
        await self.compare_stream("stream_client_resumed")
        code = await self.stop(signal.SIGTERM)
        text = Path(self.log).read_text()
        errors = [x for x in text.splitlines() if '"ERROR"' in x or "Traceback" in x]
        self.check(
            "clean_shutdown_with_open_stream", code in (0, -15) and not errors, f"exit {code}, {errors[:1]}"
        )
        client.cancel()


async def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--rpc", required=True)
    p.add_argument("--api", required=True)
    p.add_argument("--env", required=True, type=Path)
    p.add_argument("--log", required=True)
    p.add_argument("--out", required=True, type=Path)
    a = p.parse_args()
    env = dict(line.split("=", 1) for line in a.env.read_text().split())
    g = Gate(a, env)
    if await g.rpc.chain_id() != CHAIN:
        raise SystemExit("live_gate: local Anvil only")
    try:
        await g.run()
    finally:
        if g.proc is not None and g.proc.returncode is None:
            g.proc.kill()
            await g.proc.wait()
        await g.api.aclose()
        await g.rpc.aclose()
    date = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    report = {"phase": "8a", "chainId": CHAIN, "date": date, "command": "make e2e-indexer", "steps": g.steps}
    a.out.write_text(json.dumps(report, indent=2))
    failed = [s["name"] for s in g.steps if not s["ok"]]
    if failed:
        raise SystemExit(f"live_gate: FAILED {failed}")
    print(f"live_gate: {len(g.steps)}/{len(g.steps)}")


if __name__ == "__main__":
    asyncio.run(main())
