"""`agentrail-agent` CLI.

    agentrail-agent keystore new --out agent.key.json         # password from AGENT_KEYSTORE_PASSWORD
    agentrail-agent keystore import --out agent.key.json --key-env SESSION_KEY
    agentrail-agent run --mandate mandate.json --keystore agent.key.json --rpc URL --task "..." \\
        [--model claude-opus-5-5 | --script steps.json] [--budget N] [--ledger spend.json]

`run` refuses to start when the RPC's chain is not the mandate's, or the mandate allows more per payment
than the on-chain session (`x402PerPaymentCap`; 0 means no usable session): the mandate may only be
stricter.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from pathlib import Path

import httpx

from agentrail_agent.approvals import DenyAll
from agentrail_agent.budget import SpendLedger, TaskBudget, plan_task_budget
from agentrail_agent.chain import ChainReader, RpcChainReader
from agentrail_agent.loop import run_task
from agentrail_agent.mandate import Mandate
from agentrail_agent.model import DEFAULT_MODEL, ClaudeModel, Model, ScriptedModel, Step
from agentrail_agent.signer import KeystoreError, SessionSigner
from agentrail_agent.telemetry import Telemetry
from agentrail_agent.tools import Toolbox
from agentrail_agent.transport import X402Transport
from agentrail_shared.evm import Rpc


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


async def _run(a: argparse.Namespace) -> int:
    mandate = Mandate.model_validate_json(Path(a.mandate).read_text())
    signer = SessionSigner.from_keystore(Path(a.keystore), _password())
    rpc = Rpc(a.rpc)
    try:
        chain = RpcChainReader(rpc)
        await check_against_chain(mandate, chain)
        ledger = SpendLedger(Path(a.ledger) if a.ledger else None)
        spent, _ = ledger.window(await chain.now())
        task = TaskBudget(
            plan_task_budget(daily_limit=mandate.daily_limit, spent_24h=spent, requested=a.budget)
        )
        async with httpx.AsyncClient(timeout=30.0) as http:
            transport = X402Transport(
                mandate=mandate,
                signer=signer,
                chain=chain,
                ledger=ledger,
                http=http,
                approver=DenyAll(),
                telemetry=Telemetry(),
            )
            result = await run_task(
                a.task, model=_model(a), toolbox=Toolbox(transport, task), max_turns=a.max_turns
            )
    finally:
        await rpc.aclose()
    print(
        json.dumps(
            {
                "status": result.status,
                "turns": result.turns,
                "spent": result.spent,
                "payments": [p.get("tx") for p in result.payments],
                "answer": result.text,
            },
            indent=2,
        )
    )
    return 0 if result.status == "done" else 1


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=os.environ.get("AGENT_LOG_LEVEL", "WARNING"), format="%(message)s")
    p = argparse.ArgumentParser(prog="agentrail-agent")
    sub = p.add_subparsers(dest="cmd", required=True)
    ks = sub.add_parser("keystore").add_subparsers(dest="ks", required=True)
    ks.add_parser("new").add_argument("--out", required=True)
    imp = ks.add_parser("import", help="encrypt an existing session key read from an environment variable")
    imp.add_argument("--out", required=True)
    imp.add_argument("--key-env", required=True, help="name of the variable holding the 0x-prefixed key")
    run = sub.add_parser("run")
    run.add_argument("--mandate", required=True)
    run.add_argument("--keystore", required=True)
    run.add_argument("--rpc", required=True)
    run.add_argument("--task", required=True)
    run.add_argument("--model", default=DEFAULT_MODEL)
    run.add_argument("--effort", default="high", choices=["low", "medium", "high", "xhigh", "max"])
    run.add_argument("--script", help="JSON list of scripted steps instead of an LLM (tests, demos)")
    run.add_argument("--budget", type=int, help="task budget in base units (capped by the planner)")
    run.add_argument("--ledger", help="JSON file that keeps the rolling 24h spend across runs")
    run.add_argument("--max-turns", type=int, default=16)
    a = p.parse_args(argv)
    try:
        if a.cmd == "keystore":
            out = Path(a.out)
            if a.ks == "new":
                print(SessionSigner.new_keystore(out, _password()))
            else:
                print(SessionSigner.import_keystore(out, _password(), _key_from_env(a.key_env)))
            return
        sys.exit(asyncio.run(_run(a)))
    except (StartupError, KeystoreError) as e:
        raise SystemExit(f"agentrail-agent: {e}") from e
