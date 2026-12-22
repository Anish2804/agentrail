"""HTTP APIs of the dispute services (ADR-048).

Verifier:    POST /v1/attestations {jobId, input (base64)} -> {verifier, outputHash, signature}; GET /health
Challenger:  POST /v1/audits {jobId, input (base64)} -> 202; GET /v1/audits/{jobId}; GET /health
"""

from __future__ import annotations

import base64
import binascii
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from agentrail_verifier.challenger import Challenger
from agentrail_verifier.verifier import Verifier
from agentrail_worker.app import MAX_B64
from agentrail_worker.sandbox import SandboxError
from agentrail_worker.service import RefusedError


class JobInput(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    job_id: int = Field(alias="jobId", ge=1, lt=1 << 256)
    input: str = Field(min_length=1, max_length=MAX_B64)

    def data(self) -> bytes:
        try:
            return base64.b64decode(self.input, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(400, "input is not valid base64") from None


def _app(title: str) -> FastAPI:
    return FastAPI(title=title, docs_url=None, redoc_url=None, openapi_url=None)


def create_verifier_app(v: Verifier) -> FastAPI:
    app = _app("AgentRail verifier")

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"ok": True, "verifier": v.address}

    @app.post("/v1/attestations")
    async def attest(body: JobInput) -> dict[str, Any]:
        try:
            return (await v.attest(body.job_id, body.data())).model_dump(by_alias=True)
        except RefusedError as e:
            raise HTTPException(e.status, str(e)) from None
        except SandboxError:
            raise HTTPException(503, "re-run failed, nothing signed") from None

    return app


def create_challenger_app(c: Challenger) -> FastAPI:
    app = _app("AgentRail challenger")

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"ok": True}

    @app.post("/v1/audits", status_code=202)
    async def audit(body: JobInput) -> dict[str, Any]:
        try:
            await c.accept(body.job_id, body.data())
        except RefusedError as e:
            raise HTTPException(e.status, str(e)) from None
        return {"jobId": body.job_id, "state": "accepted"}

    @app.get("/v1/audits/{job_id}")
    async def get(job_id: int) -> dict[str, Any]:
        view = await c.public_view(job_id)
        if view is None:
            raise HTTPException(404, "unknown job")
        return view

    return app
