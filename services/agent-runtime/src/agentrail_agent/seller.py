"""Selling agent: another agent's work behind an x402 paywall, paid into this agent's own account (ADR-040).

    POST /v1/task  {"task": "..."}   priced (x402 exact, USDC to the selling agent's smart account)
    GET  /v1/card                    free: name, description, price, payee, network, asset
    GET  /health                     free

The paywall is the resource-server middleware of Phase 4 (`agentrail_api.x402`): no PAYMENT-SIGNATURE gives a
402; a payment that verifies runs the job; the payment settles only when the job succeeded (a failed, busy or
timed-out job answers >= 400 and is not charged).

The buyer is an untrusted principal: its task is this agent's user message, so this agent's own mandate is
what bounds the damage. Two economic rules hold by construction:
* one job may spend at most the job budget, and the job budget may not exceed the price, so a buyer cannot
  make this agent spend more than the buyer pays;
* settlement happens after the job (x402 spec flow): a buyer that revokes or pauses its own session between
  /verify and /settle gets one job unpaid. That loss is bounded by the job budget, and it is logged.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Final

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from redis.asyncio import Redis

from agentrail_agent.loop import RunResult
from agentrail_agent.tools import MAX_SUBTASK_CHARS
from agentrail_api.x402 import FacilitatorClient, PaywallConfig, Price, require_x402_payment

log = logging.getLogger("agentrail.agent.seller")
TASK_PATH: Final = "/v1/task"
SETTLE_MARGIN_S: Final = 60  # the buyer's authorization must outlive the job plus settlement

JobRunner = Callable[[str, int], Awaitable[RunResult]]  # (task, job budget) -> result


class SellerConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1, max_length=32)
    description: str = Field(min_length=1, max_length=300)
    price: int = Field(gt=0)
    job_budget: int = Field(ge=0)
    job_timeout_s: int = Field(default=120, gt=0, le=600)
    max_concurrent: int = Field(default=2, gt=0, le=16)

    @model_validator(mode="after")
    def _budget_within_price(self) -> SellerConfig:
        if self.job_budget > self.price:
            raise ValueError("job_budget must not exceed price: a buyer could make this agent spend more")
        return self


class TaskIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task: str = Field(min_length=1, max_length=MAX_SUBTASK_CHARS)


def create_seller_app(
    cfg: SellerConfig,
    paywall: PaywallConfig,
    run_job: JobRunner,
    facilitator: FacilitatorClient,
    redis: Redis,
) -> FastAPI:
    app = FastAPI(title=f"AgentRail agent: {cfg.name}", docs_url=None, redoc_url=None, openapi_url=None)
    price = Price(cfg.price, cfg.description, max_timeout_seconds=cfg.job_timeout_s + SETTLE_MARGIN_S)
    require_x402_payment(app, {("POST", TASK_PATH): price}, paywall, facilitator, redis)
    slots = asyncio.Semaphore(cfg.max_concurrent)

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"ok": True, "agent": cfg.name}

    @app.get("/v1/card")
    async def card() -> dict[str, Any]:
        return {
            "name": cfg.name,
            "description": cfg.description,
            "endpoint": paywall.public_base_url.rstrip("/") + TASK_PATH,
            "price": str(cfg.price),
            "payTo": paywall.pay_to,
            "network": paywall.network,
            "asset": paywall.asset,
        }

    @app.post(TASK_PATH)
    async def task(body: TaskIn) -> JSONResponse:
        if slots.locked():
            return JSONResponse({"error": "busy"}, status_code=503)  # not charged
        async with slots:
            try:
                result = await asyncio.wait_for(run_job(body.task, cfg.job_budget), cfg.job_timeout_s)
            except TimeoutError:
                log.warning("job_timeout")
                return JSONResponse({"error": "job_timeout"}, status_code=504)
            except Exception:
                log.exception("job_crashed")
                return JSONResponse({"error": "job_failed"}, status_code=502)
        if result.status != "done":
            return JSONResponse({"error": "job_failed", "status": result.status}, status_code=502)
        return JSONResponse(
            {
                "agent": cfg.name,
                "answer": result.text,
                "spent": result.spent,
                "payments": [p.get("tx") for p in result.payments],
            }
        )

    return app
