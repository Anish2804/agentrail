"""Phase 10c gate for the hosted compute services (ADR-066): `scripts/hosting-compute.sh` as it is, against a
private Anvil fork of Base Sepolia, so nothing is sent to the real chain. Registers the provider, then an
honest job is paid and a cheating worker is challenged and slashed by the two registered verifiers. Needs
Docker, the image agentrail-python:host (make hosting-up) and the testnet keys in .env.
"""
# ruff: noqa: PLR2004, S603, S607 (status codes; fixed commands)

from __future__ import annotations

import asyncio
import base64
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from eth_account import Account

from agentrail_shared.compute import (
    MarketplaceReader,
    SignedQuote,
    Status,
    approve_data,
    create_job_data,
    transfer_data,
)
from agentrail_shared.evm import Rpc, hex_to_bytes
from agentrail_worker.tx import TxSender

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = str(ROOT / "scripts/hosting-compute.sh")
RPC = "http://127.0.0.1:18547"
BASE, REDIS_PORT, REDIS = 18200, 18191, "agentrail-computegate-redis"
WORKER, CHALLENGER = f"http://127.0.0.1:{BASE + 20}", f"http://127.0.0.1:{BASE + 40}"
HEALTH = {"worker": 20, "verifier-1": 30, "verifier-2": 31, "challenger": 40}
MODEL = "agentrail/reference-mlp@1"
failed = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global failed  # noqa: PLW0603
    failed += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {name}" + (f"  ({detail})" if str(detail) else ""), flush=True)


def env_file() -> dict[str, str]:
    pairs = (x.split("=", 1) for x in (ROOT / ".env").read_text().splitlines() if "=" in x and x[0] != "#")
    return {k: v.strip("'\"") for k, v in pairs}


async def until(what: str, probe: object, seconds: float = 60) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if await probe():  # type: ignore[operator]
                return True
        except (httpx.HTTPError, OSError):
            pass
        await asyncio.sleep(0.3)
    print(f"     timeout: {what}", flush=True)
    return False


class Gate:
    def __init__(self, work: Path) -> None:
        self.work = work
        self.env = {
            **os.environ,
            "COMPUTE_RPC": RPC,
            "COMPUTE_STATE": str(work / "state"),
            "COMPUTE_PORT_BASE": str(BASE),
            "HOST_COMPUTE_REDIS_PORT": str(REDIS_PORT),
            "COMPUTE_NO_UNITS": "1",
            "COMPUTE_INTERVAL_S": "1",
        }
        self.procs: dict[str, subprocess.Popen[bytes]] = {}
        self.http = httpx.AsyncClient(timeout=45)
        self.rpc = Rpc(RPC)
        self.dep = json.loads((ROOT / "packages/contracts/deployments/84532.json").read_text())
        self.market = MarketplaceReader(self.rpc, self.dep["marketplace"])

    def script(self, *args: str, **env: str) -> str:
        r = subprocess.run(
            [SCRIPT, *args], env={**self.env, **env}, capture_output=True, text=True, check=False
        )
        if r.returncode:
            raise RuntimeError(f"{args[0]}: {(r.stdout + r.stderr)[-1500:]}")
        return r.stdout

    def start(self, name: str, **env: str) -> None:
        log = (self.work / f"{name}.log").open("ab")
        self.procs[name] = subprocess.Popen(
            [SCRIPT, "run", name], env={**self.env, **env}, stdout=log, stderr=log
        )

    def stop(self, name: str) -> None:
        p = self.procs.pop(name)
        p.terminate()
        try:
            p.wait(15)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()

    async def healthy(self, name: str) -> bool:
        async def probe() -> bool:
            if self.procs[name].poll() is not None:
                raise RuntimeError(f"{name} ended")
            return (await self.http.get(f"http://127.0.0.1:{BASE + HEALTH[name]}/health")).status_code == 200

        return await until(f"{name} healthy", probe)

    async def cheat(self, method: str, *params: object) -> None:
        r = await self.http.post(RPC, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        if "error" in r.json():
            raise RuntimeError(f"{method}: {r.json()['error']}")

    async def job(self, buyer: TxSender, text: bytes) -> int:
        body = {"buyer": buyer.address, "model": MODEL, "input": base64.b64encode(text).decode()}
        q = SignedQuote.model_validate((await self.http.post(f"{WORKER}/v1/quotes", json=body)).json())
        await buyer.send(self.dep["token"], approve_data(self.dep["marketplace"], q.quote.price))
        got = await buyer.send(self.dep["marketplace"], create_job_data(q))
        mine = [x for x in got.logs if str(x["address"]).lower() == self.dep["marketplace"].lower()]
        job_id = int(mine[-1]["topics"][1], 16)
        post = {"jobId": job_id, "input": body["input"]}
        codes = [
            (await self.http.post(u, json=post)).status_code
            for u in (f"{CHALLENGER}/v1/audits", f"{WORKER}/v1/jobs")
        ]
        check(f"job {job_id}: challenger and worker take it", codes == [202, 202], codes)
        return job_id

    async def reaches(self, job_id: int, status: Status, seconds: float = 60) -> bool:
        async def probe() -> bool:
            return (await self.market.job(job_id)).status is status

        return await until(f"job {job_id} {status.name}", probe, seconds)

    async def scenarios(self) -> None:
        keys = env_file()
        plan = self.script("register")
        check(
            "the plan alone sends nothing", await self.rpc.transaction_count(self.addr(keys, "PROVIDER")) == 0
        )
        self.script("register", BROADCAST="1")
        provider = await self.market.provider(self.addr(keys, "PROVIDER"))
        check(
            "the provider is registered",
            provider.active,
            f"{plan.count(' -> ')} transactions",
        )
        check("registering again changes nothing", "already registered" in self.script("register"))
        self.script("install")
        # Anvil's tip is 1 gwei, about a thousand times Base Sepolia's: the funded amounts would not last here
        for name in ("RELAYER", "CHALLENGER"):
            await self.cheat("anvil_setBalance", self.addr(keys, name), hex(10**17))
        modes = {oct(p.stat().st_mode & 0o777) for p in (self.work / "state/env").iterdir()}
        check("settings are readable by their owner only", modes == {"0o600"}, modes)
        for n in HEALTH:
            self.start(n)
        up = await asyncio.gather(*(self.healthy(n) for n in HEALTH))
        check("worker, two verifiers and challenger are up", all(up), up)
        if not all(up):
            return
        key = "0x" + secrets.token_hex(32)
        buyer = TxSender(self.rpc, hex_to_bytes(key), 84532)
        await self.cheat("anvil_setBalance", buyer.address, hex(10**16))
        deployer = TxSender(self.rpc, hex_to_bytes(keys["BASE_SEPOLIA_DEPLOYER_PRIVATE_KEY"]), 84532)
        await deployer.send(self.dep["token"], transfer_data(buyer.address, 500_000))

        honest = await self.job(buyer, b"The package arrived two days early.")
        check("honest job: receipt on-chain", await self.reaches(honest, Status.SUBMITTED))

        async def audited() -> bool:
            keys_ = await asyncio.to_thread(
                subprocess.run,
                ["docker", "exec", REDIS, "redis-cli", "-n", "1", "--scan"],
                capture_output=True,
                text=True,
                check=True,
            )
            return bool(keys_.stdout.strip())

        check("the challenger recorded it", await until("audit", audited))
        await asyncio.sleep(4)  # an audit round, before the window is closed
        await self.cheat("evm_increaseTime", 301)
        await self.cheat("evm_mine")
        check("honest job: paid after the challenge window", await self.reaches(honest, Status.FINALIZED))
        view = (await self.http.get(f"{CHALLENGER}/v1/audits/{honest}")).json()
        check("honest job: the challenger's own run agreed", view.get("state") == "passed", view.get("state"))

        self.stop("worker")
        self.start("worker", WORKER_CHEAT_MODE="lazy")
        await self.healthy("worker")
        bad = await self.job(buyer, b"Never again, it broke on the first day.")
        check("cheated job: slashed by both verifiers", await self.reaches(bad, Status.SLASHED, 90))
        check("the cheater can take no more jobs", not (await self.market.provider(provider_of(keys))).active)

    @staticmethod
    def addr(keys: dict[str, str], name: str) -> str:
        return str(Account.from_key(keys[f"BASE_SEPOLIA_{name}_KEY"]).address)


def provider_of(keys: dict[str, str]) -> str:
    return Gate.addr(keys, "PROVIDER")


async def run(work: Path) -> None:
    g = Gate(work)
    remote = env_file().get("HOST_RPC_URL") or "https://sepolia.base.org"
    anvil = subprocess.Popen(
        ["anvil", "--fork-url", remote, "--port", "18547", "--block-time", "1", "--silent"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    redis = [
        "docker",
        "run",
        "-d",
        "--rm",
        "--name",
        REDIS,
        "-m",
        "96m",
        "-p",
        f"127.0.0.1:{REDIS_PORT}:6379",
    ]
    subprocess.run([*redis, "redis:8.12.2-alpine"], check=True, capture_output=True)
    try:

        async def forked() -> bool:
            r = await g.http.post(
                RPC, json={"jsonrpc": "2.0", "id": 1, "method": "anvil_nodeInfo", "params": []}
            )
            return "result" in r.json()

        if not await until("private fork", forked):
            raise RuntimeError("no private fork")
        await g.scenarios()
    finally:
        for n in list(g.procs):
            g.stop(n)
        anvil.terminate()
        anvil.wait()
        subprocess.run(["docker", "rm", "-f", REDIS], check=False, capture_output=True)
        await g.http.aclose()
        await g.rpc.aclose()
        if failed or sys.exc_info()[0]:
            for f in sorted(work.glob("*.log")):
                print(f"--- {f.name}\n{f.read_text()[-1500:]}", file=sys.stderr)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="agentrail-compute-") as d:
        asyncio.run(run(Path(d)))
    print(json.dumps({"gate": "compute-hosting", "failed": failed}))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
