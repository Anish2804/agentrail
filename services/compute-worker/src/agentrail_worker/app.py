"""Worker HTTP API (ADR-045).

GET  /health                 liveness + queue lag + live consumers
GET  /v1/models              models, prices (token base units), on-chain model ids
POST /v1/quotes              {buyer, model, input (base64)} -> signed EIP-712 Quote (for createJob)
POST /v1/jobs                {jobId, input (base64)} -> 202; checked against the on-chain job, then queued
GET  /v1/jobs/{jobId}        state, output (base64) and outputHash once the receipt is on-chain
"""

from __future__ import annotations

import base64
import binascii
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from agentrail_worker.service import RefusedError, Worker

MAX_B64 = 16_384  # > base64 of the largest model input; the model limit is checked after decoding


class QuoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    buyer: str = Field(pattern=r"^0x[0-9a-fA-F]{40}$")
    model: str = Field(min_length=1, max_length=128)
    input: str = Field(min_length=1, max_length=MAX_B64)


class JobIn(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    job_id: int = Field(alias="jobId", ge=1, lt=1 << 256)
    input: str = Field(min_length=1, max_length=MAX_B64)


def _decode(v: str) -> bytes:
    try:
        return base64.b64decode(v, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(400, "input is not valid base64") from None


def create_app(worker: Worker) -> FastAPI:
    app = FastAPI(title="AgentRail compute worker", docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"ok": True, "queueLag": await worker.queue.lag(), "consumers": await worker.queue.consumers()}

    @app.get("/v1/models")
    async def models() -> dict[str, Any]:
        cfg = worker.cfg
        return {
            "chainId": cfg.chain_id,
            "marketplace": cfg.marketplace,
            "provider": cfg.provider,
            "models": worker.catalog(),
        }

    @app.post("/v1/quotes")
    async def quote(body: QuoteIn) -> dict[str, Any]:
        try:
            sq = await worker.quote(body.buyer, body.model, _decode(body.input))
        except RefusedError as e:
            raise HTTPException(e.status, str(e)) from None
        return sq.model_dump(by_alias=True)

    @app.post("/v1/jobs", status_code=202)
    async def submit(body: JobIn) -> dict[str, Any]:
        try:
            state = await worker.accept(body.job_id, _decode(body.input))
        except RefusedError as e:
            raise HTTPException(e.status, str(e)) from None
        return {"jobId": body.job_id, "state": state.value}

    @app.get("/v1/jobs/{job_id}")
    async def job(job_id: int) -> dict[str, Any]:
        rec = await worker.store.get(job_id)
        if rec is None:
            raise HTTPException(404, "unknown job")
        return rec.to_wire()

    return app
