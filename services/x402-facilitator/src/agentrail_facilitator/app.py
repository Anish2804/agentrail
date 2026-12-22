"""HTTP API (x402 v2 facilitator interface, section 7) plus /payments[/{id}], /health and /metrics."""

from __future__ import annotations

import hmac
import logging
import re
import time
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Final

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from pydantic import ValidationError
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from agentrail_facilitator.service import Facilitator
from agentrail_shared.x402 import errors
from agentrail_shared.x402.models import FacilitatorRequest, SettleResponse, VerifyResponse

log = logging.getLogger("agentrail.facilitator.http")
MAX_BODY: Final = 64 * 1024
_ID_RE: Final = re.compile(r"^0x[0-9a-f]{64}$")


def _json(body: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status)


def create_app(f: Facilitator, redis: Redis, engine: AsyncEngine) -> FastAPI:
    app = FastAPI(title="AgentRail x402 facilitator", docs_url=None, redoc_url=None, openapi_url=None)
    keys = f.settings.bearer_keys
    rpm = f.settings.requests_per_minute

    _install_guard(app, keys, rpm, redis)

    async def parse(request: Request) -> FacilitatorRequest | None:
        try:
            raw = await request.body()
            if len(raw) > MAX_BODY:
                return None
            return FacilitatorRequest.model_validate_json(raw)
        except ValidationError:
            return None

    @app.get("/supported")
    async def supported() -> JSONResponse:
        return _json(f.supported().wire())

    @app.post("/verify")
    async def verify(request: Request) -> JSONResponse:
        req = await parse(request)
        if req is None:
            return _json(VerifyResponse(is_valid=False, invalid_reason=errors.INVALID_PAYLOAD).wire(), 400)
        try:
            return _json((await f.verify(req)).wire())
        except Exception:
            log.exception("verify_error")
            return _json(VerifyResponse(is_valid=False, invalid_reason=errors.UNEXPECTED_VERIFY).wire(), 500)

    @app.post("/settle")
    async def settle(request: Request) -> JSONResponse:
        req = await parse(request)
        net = f.settings.network
        if req is None:
            body = SettleResponse(
                success=False, error_reason=errors.INVALID_PAYLOAD, transaction="", network=net
            )
            return _json(body.wire(), 400)
        try:
            return _json((await f.settle(req)).wire())
        except Exception:
            log.exception("settle_error")
            body = SettleResponse(
                success=False, error_reason=errors.UNEXPECTED_SETTLE, transaction="", network=net
            )
            return _json(body.wire(), 500)

    @app.get("/payments/{payment_id}")
    async def payment(payment_id: str) -> JSONResponse:
        if not _ID_RE.fullmatch(payment_id):
            return _json({"error": "payment id is 0x + 64 lowercase hex"}, 400)
        row = await f.store.get(payment_id)
        if row is None:
            return _json({"error": "not found"}, 404)
        return _json(row.public())

    _install_operator(app, f)
    _install_ops(app, f, redis, engine)
    return app


def _install_operator(app: FastAPI, f: Facilitator) -> None:
    """GET /payments: every payment, failed ones included. Operator only, and absent without a token."""
    secret = f.settings.operator_token.get_secret_value()
    if not secret:
        return

    @app.get("/payments")
    async def payments(request: Request, limit: Annotated[int, Query(ge=1, le=200)] = 50) -> JSONResponse:
        sent = request.headers.get("authorization", "")
        if not hmac.compare_digest(sent.encode(), f"Bearer {secret}".encode()):
            return _json({"error": "unauthorized"}, 401)
        rows = await f.store.recent(f.settings.network, limit)
        return _json({"network": f.settings.network, "payments": [r.public() for r in rows]})


def _install_guard(app: FastAPI, keys: frozenset[str], rpm: int, redis: Redis) -> None:
    """Body cap; bearer auth (if configured) and a per-client per-minute budget on /verify and /settle."""

    @app.middleware("http")
    async def guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        if int(request.headers.get("content-length") or 0) > MAX_BODY:
            return _json({"error": "body too large"}, 413)
        if request.url.path in ("/verify", "/settle"):
            if keys:
                auth = request.headers.get("authorization", "")
                token = auth[7:] if auth.lower().startswith("bearer ") else ""
                if not any(hmac.compare_digest(token.encode(), k.encode()) for k in keys):
                    return _json({"error": "unauthorized"}, 401)
            client = request.client.host if request.client else "unknown"
            bucket = f"agentrail:facilitator:rl:{client}:{int(time.time() // 60)}"
            n = await redis.incr(bucket)
            if n == 1:
                await redis.expire(bucket, 120)
            if n > rpm:
                return _json({"error": "rate limit"}, 429)
        return await call_next(request)


def _install_ops(app: FastAPI, f: Facilitator, redis: Redis, engine: AsyncEngine) -> None:
    @app.get("/health")
    async def health() -> JSONResponse:
        checks: dict[str, bool] = {}
        try:
            async with engine.connect() as c:
                await c.execute(text("SELECT 1"))
            checks["postgres"] = True
        except Exception:
            checks["postgres"] = False
        try:
            checks["redis"] = bool(await redis.ping())
        except Exception:
            checks["redis"] = False
        try:
            checks["chain"] = await f.rpc.chain_id() == f.settings.chain_id
            balance = await f.rpc.balance(f.sender.address)
        except Exception:
            checks["chain"], balance = False, -1
        ok = all(checks.values())
        body = {
            "ok": ok,
            "network": f.settings.network,
            "signer": f.sender.address,
            "signerBalanceWei": str(balance),
            **checks,
        }
        return _json(body, 200 if ok else 503)

    @app.get("/metrics")
    async def metrics() -> PlainTextResponse:
        counts = await f.store.counts(f.settings.network)
        gauge = f.metrics.registry
        text_out = gauge.render() + "".join(
            f'agentrail_x402_payments{{status="{s}"}} {n}\n' for s, n in sorted(counts.items())
        )
        return PlainTextResponse(text_out, media_type="text/plain; version=0.0.4")
