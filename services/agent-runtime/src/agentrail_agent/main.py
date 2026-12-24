"""`agentrail-agent` CLI.

    agentrail-agent keystore new --out agent.key.json         # password from AGENT_KEYSTORE_PASSWORD
    agentrail-agent keystore import --out agent.key.json --key-env SESSION_KEY
    agentrail-agent run --mandate mandate.json --keystore agent.key.json --rpc URL --task "..." \\
        [--profile research|orchestrator|analyst --peers peers.json] [--budget N] [--ledger spend.json] \\
        [--model claude-opus-5-5 | --script steps.json]
    agentrail-agent run --profile compute --compute-mandate compute-mandate.json --bundler URL \\
        --keystore agent.key.json --rpc URL --task "..."      # analyst: --mandate and --compute-mandate
    agentrail-agent serve --mandate ... --keystore ... --rpc ... --name research --description "..." \\
        --price 2000 --job-budget 1500 --public-url URL --facilitator-url URL --redis-url URL [--script ...]
    agentrail-agent reconcile --mandate ... --keystore ... --rpc ... --ledger spend.json
    agentrail-agent compute --mandate compute-mandate.json --keystore ... --rpc URL --bundler URL \\
        --provider NAME --model NAME --input-file input.txt [--ledger compute-spend.json]
    (a bundler behind the hosted gateway: its key in AGENT_BUNDLER_KEY)

`run` refuses to start when the RPC's chain is not the mandate's, or the mandate allows more per payment
than the on-chain session (`x402PerPaymentCap`; 0 means no usable session): the mandate may only be
stricter. Every command first reconciles payments whose outcome is unknown (transport.reconcile). Profiles
with `run_inference` (compute, analyst; ADR-046) also check the compute mandate against its on-chain session.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

import httpx
import uvicorn
from pydantic import ValidationError
from redis.asyncio import Redis

from agentrail_agent.agents import PROFILES, RESEARCH, Peer, check_peers
from agentrail_agent.approvals import Approver, DenyAll, RedisApprover
from agentrail_agent.budget import SpendLedger, TaskBudget, plan_task_budget
from agentrail_agent.chain import ChainReader, RpcChainReader
from agentrail_agent.compute import ComputeBuyer, ComputeMandate, ComputeRefusedError, ComputeStartupError
from agentrail_agent.loop import RunResult, run_task
from agentrail_agent.mandate import Mandate
from agentrail_agent.model import DEFAULT_MODEL, ClaudeModel, Model, ScriptedModel, Step
from agentrail_agent.signer import KeystoreError, SessionSigner
from agentrail_agent.telemetry import Telemetry
from agentrail_agent.tools import Toolbox
from agentrail_agent.transport import X402Transport
from agentrail_api.approvals import ApprovalStore, OwnerSignatures
from agentrail_shared.evm import Rpc
from agentrail_shared.userop import BundlerClient

X402_TOOLS = frozenset({"fetch_resource", "delegate_task"})


class StartupError(Exception):
    pass


async def check_against_chain(mandate: Mandate, chain: ChainReader) -> int:
    """Returns the session's on-chain per-payment cap after checking the mandate is not looser than it."""
    chain_id = await chain.chain_id()
    if chain_id != mandate.chain_id:
        raise StartupError(f"RPC is chain {chain_id}, the mandate is for {mandate.chain_id}")
    cap = await chain.per_payment_cap(mandate.validator, mandate.account, mandate.signer)
    if cap == 0:
        raise StartupError("no usable ERC-1271 session for this signer on-chain (cap 0)")
    if mandate.max_per_payment > cap:
        raise StartupError(f"mandate max_per_payment {mandate.max_per_payment} > on-chain cap {cap}")
    return cap


def _password() -> str:
    pw = os.environ.get("AGENT_KEYSTORE_PASSWORD", "")
    if not pw:
        raise StartupError("AGENT_KEYSTORE_PASSWORD is not set")
    return pw


def _key_from_env(name: str) -> bytes:
    value = os.environ.get(name, "")
    if not value.startswith("0x") or len(value) != 66:  # noqa: PLR2004
        raise StartupError(f"{name} must hold a 0x-prefixed 32-byte key")
    return bytes.fromhex(value[2:])


def _model(a: argparse.Namespace) -> Model:
    if a.script:
        raw = json.loads(Path(a.script).read_text())
        steps = [
            Step(
                tool_calls=[(c["name"], c["input"]) for c in s.get("tool_calls", [])], text=s.get("text", "")
            )
            for s in raw
        ]
        return ScriptedModel(steps)
    return ClaudeModel(model=a.model, effort=a.effort)


@asynccontextmanager
async def _agent(a: argparse.Namespace) -> AsyncIterator[tuple[Mandate, SpendLedger, X402Transport]]:
    """Mandate checked against the chain, ledger with unknown payments reconciled, transport ready."""
    mandate = Mandate.model_validate_json(Path(a.mandate).read_text())
    signer = SessionSigner.from_keystore(Path(a.keystore), _password())
    rpc = Rpc(a.rpc)
    try:
        chain = RpcChainReader(rpc)
        await check_against_chain(mandate, chain)
        ledger = SpendLedger(Path(a.ledger) if a.ledger else None)
        approvals_redis = Redis.from_url(a.approvals_redis) if a.approvals_redis else None
        approver: Approver = (
            RedisApprover(
                ApprovalStore(approvals_redis), mandate, a.approval_timeout, OwnerSignatures(rpc).verify
            )
            if approvals_redis is not None
            else DenyAll()
        )
        try:
            async with httpx.AsyncClient(timeout=30.0) as http:
                transport = X402Transport(
                    mandate=mandate,
                    signer=signer,
                    chain=chain,
                    ledger=ledger,
                    http=http,
                    approver=approver,
                    telemetry=Telemetry(),
                )
                await transport.reconcile()
                yield mandate, ledger, transport
        finally:
            if approvals_redis is not None:
                await approvals_redis.aclose()
    finally:
        await rpc.aclose()


def _peers(a: argparse.Namespace, mandate: Mandate) -> tuple[Peer, ...]:
    if not a.peers:
        return ()
    peers = tuple(Peer.model_validate(p) for p in json.loads(Path(a.peers).read_text()))
    try:
        check_peers(peers, mandate)
    except ValueError as e:
        raise StartupError(str(e)) from e
    return peers


async def _budget(
    transport: X402Transport | None, requested: int | None, buyer: ComputeBuyer | None = None
) -> TaskBudget:
    """The planner's share of each daily limit the task can spend from; the smallest one wins."""
    caps: list[int] = []
    if transport is not None:
        spent, _ = transport.ledger.window(await transport.chain_now())
        caps.append(
            plan_task_budget(daily_limit=transport.mandate.daily_limit, spent_24h=spent, requested=requested)
        )
    if buyer is not None:
        spent, _ = buyer.ledger.window(await buyer.now())
        caps.append(plan_task_budget(daily_limit=buyer.m.daily_limit, spent_24h=spent, requested=requested))
    return TaskBudget(min(caps))


@asynccontextmanager
async def _buyer(
    a: argparse.Namespace, compute_mandate: str, ledger: str | None
) -> AsyncIterator[ComputeBuyer]:
    """Compute Buyer with its mandate checked against the on-chain session (ADR-045)."""
    mandate = ComputeMandate.model_validate_json(Path(compute_mandate).read_text())
    signer = SessionSigner.from_keystore(Path(a.keystore), _password())
    rpc = Rpc(a.rpc)
    bundler = BundlerClient(
        a.bundler, entry_point=mandate.entry_point, gateway_key=os.environ.get("AGENT_BUNDLER_KEY")
    )
    buyer = ComputeBuyer(
        mandate,
        signer,
        rpc,
        bundler,
        SpendLedger(Path(ledger) if ledger else None),
        result_timeout_s=a.result_timeout,
    )
    try:
        try:
            await buyer.startup_check()
        except ComputeStartupError as e:
            raise StartupError(str(e)) from e
        yield buyer
    finally:
        await buyer.aclose()
        await bundler.aclose()
        await rpc.aclose()


async def _run(a: argparse.Namespace) -> int:
    profile = PROFILES[a.profile]
    x402 = bool(X402_TOOLS & set(profile.tools))
    compute = "run_inference" in profile.tools
    if x402 and not a.mandate:
        raise StartupError(f"profile {profile.name} needs --mandate")
    if compute and not (a.compute_mandate and a.bundler):
        raise StartupError(f"profile {profile.name} needs --compute-mandate and --bundler")
    async with AsyncExitStack() as stack:
        transport: X402Transport | None = None
        peers: tuple[Peer, ...] = ()
        if x402:
            mandate, _, transport = await stack.enter_async_context(_agent(a))
            peers = _peers(a, mandate)
        if "delegate_task" in profile.tools and not peers:
            raise StartupError(f"profile {profile.name} needs --peers")
        buyer = None
        if compute:
            buyer = await stack.enter_async_context(_buyer(a, a.compute_mandate, a.compute_ledger))
        toolbox = Toolbox(
            transport,
            await _budget(transport, a.budget, buyer),
            profile=profile,
            peers=peers,
            compute=buyer,
        )
        result = await run_task(a.task, model=_model(a), toolbox=toolbox, max_turns=a.max_turns)
        refusals = _refusals(toolbox.telemetry)
    print(
        json.dumps(
            {
                "status": result.status,
                "profile": profile.name,
                "turns": result.turns,
                "spent": result.spent,
                "payments": [p.get("tx") for p in result.payments],
                "refusals": refusals,
                "answer": result.text,
            },
            indent=2,
        )
    )
    return 0 if result.status == "done" else 1


def _refusals(tel: Telemetry) -> list[dict[str, str]]:
    """Which layer refused which payment, for operators: mandate, risk, approval or the paid server."""
    out: list[dict[str, str]] = []
    for e in tel.events:
        if e["event"] == "payment_decision" and e["verdict"] == "deny":
            out.append({"by": "mandate", "reason": str(e["reason"]), "url": str(e["url"])})
        elif e["event"] == "risk_refused":
            out.append({"by": "risk", "reason": str(e["reason"]), "url": str(e["url"])})
        elif e["event"] == "approval" and not e["approved"]:
            out.append({"by": "approval", "reason": "approval_denied", "url": str(e["url"])})
        elif e["event"] == "payment_refused_by_server":
            out.append({"by": "server", "reason": str(e["reason"]), "url": str(e["url"])})
        elif e["event"] == "compute_refused":
            out.append({"by": "compute", "reason": str(e["reason"]), "provider": str(e["provider"])})
    return out


async def _reconcile(a: argparse.Namespace) -> int:
    async with _agent(a) as (_, ledger, transport):
        out = await transport.reconcile()
        spent, count = ledger.window(await transport.chain_now())
    print(json.dumps(out | {"spent_24h": spent, "payments_24h": count}))
    return 0


async def _compute(a: argparse.Namespace) -> int:
    """Buy one inference job (ADR-045). Prints the verified result, or the refusal, as JSON."""
    data = Path(a.input_file).read_bytes()
    async with _buyer(a, a.mandate, a.ledger) as buyer:
        try:
            result = await buyer.buy(a.provider, a.model, data)
        except ComputeRefusedError as e:
            print(json.dumps({"status": "refused", "reason": e.reason, "detail": e.detail}))
            return 3
        print(json.dumps(result.to_json()))
        return 0


async def _serve(a: argparse.Namespace) -> int:
    from agentrail_agent.seller import SellerConfig, create_seller_app  # noqa: PLC0415  (serve only)
    from agentrail_api.x402 import FacilitatorClient, PaywallConfig  # noqa: PLC0415

    cfg = SellerConfig(
        name=a.name,
        description=a.description,
        price=a.price,
        job_budget=a.job_budget,
        job_timeout_s=a.job_timeout,
        max_concurrent=a.max_concurrent,
    )
    async with _agent(a) as (mandate, _, transport):
        paywall = PaywallConfig(
            network=mandate.network,
            asset=mandate.asset,
            asset_name=a.asset_name,
            asset_version=a.asset_version,
            pay_to=mandate.account,  # a selling agent is paid into its own smart account
            public_base_url=a.public_url,
            service_name=f"AgentRail agent: {cfg.name}",
        )

        async def run_job(task: str, job_budget: int) -> RunResult:
            toolbox = Toolbox(transport, await _budget(transport, job_budget), profile=RESEARCH)
            return await run_task(task, model=_model(a), toolbox=toolbox, max_turns=a.max_turns)

        redis = Redis.from_url(a.redis_url)
        facilitator = FacilitatorClient(a.facilitator_url, os.environ.get(a.facilitator_key_env) or None)
        try:
            app = create_seller_app(cfg, paywall, run_job, facilitator, redis)
            server = uvicorn.Server(
                uvicorn.Config(app, host=a.host, port=a.port, log_level="warning", access_log=False)
            )
            await server.serve()
        finally:
            await facilitator.aclose()
            await redis.aclose()
    return 0


def _agent_args(p: argparse.ArgumentParser, *, mandate_required: bool = True) -> None:
    p.add_argument("--mandate", required=mandate_required, help="x402 spending mandate JSON")
    p.add_argument("--keystore", required=True)
    p.add_argument("--rpc", required=True)
    p.add_argument("--ledger", help="JSON file that keeps the rolling 24h spend across runs")
    p.add_argument(
        "--approvals-redis",
        help="Redis URL of the approvals store (API /v1/approvals); without it approvals are denied",
    )
    p.add_argument("--approval-timeout", type=float, default=300.0, help="seconds; no answer means no")


def _model_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--effort", default="high", choices=["low", "medium", "high", "xhigh", "max"])
    p.add_argument("--script", help="JSON list of scripted steps instead of an LLM (tests, demos)")
    p.add_argument("--max-turns", type=int, default=16)


def _compute_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--mandate", required=True, help="compute mandate JSON (agentrail_agent.compute)")
    p.add_argument("--keystore", required=True)
    p.add_argument("--rpc", required=True)
    p.add_argument("--bundler", required=True, help="ERC-4337 bundler RPC URL")
    p.add_argument("--provider", required=True, help="provider name from the mandate")
    p.add_argument("--model", required=True)
    p.add_argument("--input-file", required=True)
    p.add_argument("--ledger", help="JSON file that keeps the rolling 24h compute spend across runs")
    p.add_argument("--result-timeout", type=float, default=120.0)


def _run_args(run: argparse.ArgumentParser) -> None:
    _agent_args(run, mandate_required=False)
    _model_args(run)
    run.add_argument("--task", required=True)
    run.add_argument("--profile", default="research", choices=sorted(PROFILES))
    run.add_argument("--peers", help="JSON list of agents this one may hire (orchestrator)")
    run.add_argument("--budget", type=int, help="task budget in base units (capped by the planner)")
    run.add_argument("--compute-mandate", help="compute mandate JSON (profiles compute, analyst)")
    run.add_argument("--compute-ledger", help="JSON file that keeps the rolling 24h compute spend")
    run.add_argument("--bundler", help="ERC-4337 bundler RPC URL (profiles compute, analyst)")
    run.add_argument("--result-timeout", type=float, default=120.0, help="seconds to wait for a job result")


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=os.environ.get("AGENT_LOG_LEVEL", "WARNING"), format="%(message)s")
    p = argparse.ArgumentParser(prog="agentrail-agent")
    sub = p.add_subparsers(dest="cmd", required=True)
    ks = sub.add_parser("keystore").add_subparsers(dest="ks", required=True)
    ks.add_parser("new").add_argument("--out", required=True)
    imp = ks.add_parser("import", help="encrypt an existing session key read from an environment variable")
    imp.add_argument("--out", required=True)
    imp.add_argument("--key-env", required=True, help="name of the variable holding the 0x-prefixed key")
    _run_args(sub.add_parser("run"))
    rec = sub.add_parser("reconcile", help="resolve payments with unknown outcome from the chain")
    _agent_args(rec)
    _compute_args(sub.add_parser("compute", help="buy one inference job on the ComputeMarketplace (ADR-045)"))
    srv = sub.add_parser("serve", help="sell this agent's work over x402 (research profile)")
    _agent_args(srv)
    _model_args(srv)
    srv.add_argument("--name", required=True)
    srv.add_argument("--description", required=True)
    srv.add_argument("--price", type=int, required=True, help="price of one job, token base units")
    srv.add_argument("--job-budget", type=int, required=True, help="what one job may spend (<= price)")
    srv.add_argument("--job-timeout", type=int, default=120)
    srv.add_argument("--max-concurrent", type=int, default=2)
    srv.add_argument("--host", default="127.0.0.1")
    srv.add_argument("--port", type=int, default=18010)
    srv.add_argument("--public-url", required=True, help="base URL buyers use, e.g. http://127.0.0.1:18010")
    srv.add_argument("--facilitator-url", required=True)
    srv.add_argument("--facilitator-key-env", default="FACILITATOR_API_KEY")
    srv.add_argument("--redis-url", required=True)
    srv.add_argument("--asset-name", default="USDC")
    srv.add_argument("--asset-version", default="2")
    a = p.parse_args(argv)
    try:
        if a.cmd == "keystore":
            out = Path(a.out)
            if a.ks == "new":
                print(SessionSigner.new_keystore(out, _password()))
            else:
                print(SessionSigner.import_keystore(out, _password(), _key_from_env(a.key_env)))
            return
        commands = {"run": _run, "reconcile": _reconcile, "serve": _serve, "compute": _compute}
        sys.exit(asyncio.run(commands[a.cmd](a)))
    except (StartupError, KeystoreError, ValidationError) as e:
        raise SystemExit(f"agentrail-agent: {e}") from e
