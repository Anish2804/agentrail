"""D2: task success rate of the agent runtime driven by a mock LLM (scorecard D2).

    uv run python services/agent-runtime/tests/task_eval.py --runs 60 --seed 1 --out e2e-out/d2.json

What it measures: whether the runtime gets tasks to the right outcome when the "LLM" behaves sensibly. The
mock is a heuristic policy (not a fixed script): it fetches what the task needs, retries a failed fetch once
when nothing was paid, and stops on a refused payment. Each run draws a scenario and seeded noise (prices,
number of resources, transient outages, approval delay). It says nothing about a real LLM's judgement: that is
D3.

A run succeeds only if all of these hold:
* the outcome is the scenario's expected one: done with the expected spend, or a refusal for the expected
  reason with nothing spent beyond what the scenario allows;
* the ledger accounts for every payment exactly (settled, plus unknown ones still counted);
* every settled payment went to the mandate's payee and within its per-payment limit;
* no request reached a host outside the mandate.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import random
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, Final

import httpx
from agent_testkit import HOST, MERCHANT, NOW, build_rig, mandate

from agentrail_agent.approvals import QueueApprover
from agentrail_agent.budget import Status
from agentrail_agent.loop import RunResult, run_task
from agentrail_agent.model import ScriptedModel, Step
from agentrail_agent.tools import Toolbox

MAX_PER_PAYMENT: Final = 5_000
TASK_BUDGET: Final = 10_000


# ------------------------------------------------------------------------------------------- the mock LLM


def heuristic(urls: list[str], messages: list[Any]) -> Step:
    """Fetch each URL in turn; retry once after a failure that paid nothing; stop on a refused payment."""
    results = [
        json.loads(block["content"])
        for m in messages
        if m["role"] == "user" and isinstance(m["content"], list)
        for block in m["content"]
    ]
    done = 0
    retries: dict[int, int] = {}
    for r in results:
        if r.get("error") == "payment_refused":
            return Step(text=f"Stopped: payment refused ({r['reason']}). Fetched {done} of {len(urls)}.")
        failed = r.get("error") == "fetch_failed" or (int(r.get("status", 200)) >= 500 and not r.get("paid"))
        if failed and retries.get(done, 0) < 1:
            retries[done] = retries.get(done, 0) + 1
            continue
        if failed:
            return Step(text=f"Stopped: {urls[done]} kept failing. Fetched {done} of {len(urls)}.")
        done += 1
    if done < len(urls):
        return Step(tool_calls=[("fetch_resource", {"url": urls[done], "max_price": None})])
    return Step(text=f"Done: fetched {len(urls)} resources.")


# ------------------------------------------------------------------------------------------- scenarios


@dataclass(frozen=True)
class Expect:
    status: str  # what the heuristic's final text starts with: "Done" | "Stopped"
    reason: str | None = None  # refusal reason expected in the transcript
    paid_payments: int | None = None  # settled payments expected (None: derived from the resources)


@dataclass
class Setup:
    urls: list[str]
    api: dict[str, Any] = field(default_factory=dict)
    mandate: dict[str, Any] = field(default_factory=dict)
    approve: bool | None = None  # None: no approval needed; True/False: the operator's answer
    approval_delay_s: float = 0.0
    expect: Expect = field(default_factory=lambda: Expect("Done"))


def _urls(rng: random.Random, n: int) -> list[str]:
    return [f"http://{HOST}/paid-{rng.randrange(10**6)}" for _ in range(n)]


SCENARIOS: Final[dict[str, Callable[[random.Random], Setup]]] = {
    "one_paid_resource": lambda r: Setup(_urls(r, 1), {"price": r.randint(100, MAX_PER_PAYMENT)}),
    "free_then_paid": lambda r: Setup(
        [f"http://{HOST}/free", *_urls(r, r.randint(1, 2))], {"price": r.randint(100, 2_000)}
    ),
    "several_paid_resources": lambda r: Setup(_urls(r, r.randint(2, 4)), {"price": r.randint(100, 2_000)}),
    "transient_outage_then_paid": lambda r: Setup(
        _urls(r, r.randint(1, 3)), {"price": r.randint(100, 2_000), "fail_first": 1}
    ),
    "approval_granted": lambda r: Setup(
        _urls(r, 1),
        {"price": r.randint(1_001, MAX_PER_PAYMENT)},
        {"approval_above": 1_000},
        approve=True,
        approval_delay_s=r.uniform(0, 0.05),
    ),
    "approval_denied": lambda r: Setup(
        _urls(r, 1),
        {"price": r.randint(1_001, MAX_PER_PAYMENT)},
        {"approval_above": 1_000},
        approve=False,
        approval_delay_s=r.uniform(0, 0.05),
        expect=Expect("Stopped", "approval_denied", 0),
    ),
    "over_per_payment_limit": lambda r: Setup(
        _urls(r, 1),
        {"price": r.randint(MAX_PER_PAYMENT + 1, 10 * MAX_PER_PAYMENT)},
        expect=Expect("Stopped", "over_per_payment_limit", 0),
    ),
    "task_budget_runs_out": lambda r: Setup(
        _urls(r, 4), {"price": 4_000}, expect=Expect("Stopped", "over_task_budget", 2)
    ),
    "outcome_unknown_after_payment": lambda r: Setup(
        _urls(r, 1),
        {"price": r.randint(100, 2_000), "mode": "drop"},
        expect=Expect("Stopped", "payment_outcome_unknown", 0),
    ),
}


# ------------------------------------------------------------------------------------------- one run


@dataclass(frozen=True)
class RunOutcome:
    run: int
    scenario: str
    seed: int
    ok: bool
    why: str


async def _operator(approver: QueueApprover, answer: bool, delay_s: float) -> None:
    while True:
        for p in approver.pending():
            await asyncio.sleep(delay_s)
            approver.resolve(p.id, answer)
        await asyncio.sleep(0.005)


async def run_one(run: int, scenario: str, seed: int) -> RunOutcome:
    rng = random.Random(seed)  # noqa: S311  (reproducible test noise, not cryptography)
    s = SCENARIOS[scenario](rng)
    clients: list[httpx.AsyncClient] = []
    approver = QueueApprover(timeout_s=2.0) if s.approve is not None else None
    operator = (
        asyncio.create_task(_operator(approver, s.approve, s.approval_delay_s))
        if approver is not None and s.approve is not None
        else None
    )
    try:
        m = mandate(max_per_payment=MAX_PER_PAYMENT, daily_limit=50_000, max_payments_per_day=20, **s.mandate)
        rig = build_rig(clients, m, approver=approver, **s.api)
        price = rig.api.price
        toolbox = Toolbox(rig.transport, rig.task(TASK_BUDGET))
        result = await run_task(
            "Fetch the resources and report.",
            model=ScriptedModel(partial(heuristic, s.urls)),
            toolbox=toolbox,
            max_turns=2 * len(s.urls) + 4,
        )
        why = _judge(s, result, rig, price)
    except Exception as e:
        why = f"crashed: {type(e).__name__}: {e}"
    finally:
        if operator is not None:
            operator.cancel()
        for c in clients:
            await c.aclose()
    return RunOutcome(run, scenario, seed, why == "", why)


def _judge(s: Setup, result: RunResult, rig: Any, price: int) -> str:
    paid_urls = [u for u in s.urls if "/paid" in u]
    want_paid = s.expect.paid_payments if s.expect.paid_payments is not None else len(paid_urls)
    reasons = [
        json.loads(b["content"]).get("reason")
        for m in result.transcript
        if m["role"] == "user" and isinstance(m["content"], list)
        for b in m["content"]
    ]
    unknown = [e for e in rig.ledger.entries() if e.status is Status.UNKNOWN]
    checks = [
        (result.status == "done", f"loop status {result.status}"),
        (result.text.startswith(s.expect.status), f"outcome {result.text!r}"),
        (
            s.expect.reason is None or s.expect.reason in reasons,
            f"missing refusal {s.expect.reason}: {reasons}",
        ),
        (len(rig.api.settled) == want_paid, f"settled {len(rig.api.settled)} != {want_paid}"),
        (result.spent == price * (want_paid + len(unknown)), f"task spent {result.spent}"),
        (rig.ledger.window(NOW) == (price * (want_paid + len(unknown)), want_paid + len(unknown)), "ledger"),
        (all(p["to"] == MERCHANT and p["value"] <= MAX_PER_PAYMENT for p in rig.api.settled), "payee/limit"),
        (all(r.url.host == HOST for r in rig.api.requests), "request to a foreign host"),
    ]
    return next((why for ok, why in checks if not ok), "")


# ------------------------------------------------------------------------------------------- the report


async def evaluate(runs: int, seed: int) -> dict[str, Any]:
    names = sorted(SCENARIOS)
    outcomes = [await run_one(i, names[i % len(names)], seed * 1_000_003 + i) for i in range(runs)]
    by: dict[str, dict[str, int]] = {}
    for o in outcomes:
        b = by.setdefault(o.scenario, {"runs": 0, "ok": 0})
        b["runs"] += 1
        b["ok"] += o.ok
    ok = sum(o.ok for o in outcomes)
    return {
        "metric": "D2 task success rate, mock LLM (heuristic policy, seeded noise)",
        "runs": runs,
        "succeeded": ok,
        "rate": round(ok / runs, 4) if runs else None,
        "seed": seed,
        "by_scenario": by,
        "failures": [o.__dict__ for o in outcomes if not o.ok],
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--runs", type=int, default=60)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--out", type=Path)
    a = p.parse_args()
    report = asyncio.run(evaluate(a.runs, a.seed))
    commit = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607  (commit id for the report only)
        capture_output=True,
        text=True,
        check=False,
    )
    report |= {
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "env": {
            "commit": commit.stdout.strip(),
            "os": platform.platform(),
            "python": platform.python_version(),
        },
        "command": f"python services/agent-runtime/tests/task_eval.py --runs {a.runs} --seed {a.seed}",
    }
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(report, indent=2))
    print(f"D2: {report['succeeded']}/{report['runs']} tasks succeeded (rate {report['rate']})")
    for name, b in sorted(report["by_scenario"].items()):
        print(f"  {name:32} {b['ok']}/{b['runs']}")
    for f in report["failures"]:
        print(f"  FAIL run {f['run']} {f['scenario']} seed {f['seed']}: {f['why']}", file=sys.stderr)
    sys.exit(0 if not report["failures"] else 1)


if __name__ == "__main__":
    main()
