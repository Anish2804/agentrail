"""Read API and live stream. Public chain data only; every answer names the block it is true at (`asOf`).

GET /v1/status · /v1/accounts · /v1/accounts/{address} · /v1/providers
GET /v1/jobs · /v1/jobs/{marketplace}/{jobId}
GET /v1/events (newest first, page with `before`) · /v1/stream (server-sent events, resume with Last-Event-ID)
GET /health · /metrics
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Mapping
from typing import Annotated, Any, Final, Literal

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse

from agentrail_indexer.indexer import Indexer
from agentrail_indexer.store import NotIndexedError, Row, State, Store
from agentrail_shared.evm import ADDRESS_RE, checksum

Status = Literal["created", "submitted", "challenged", "finalized", "reclaimed", "slashed"]
_BATCH: Final = 200
_MAX_SEQ: Final = (1 << 63) - 1
STALE_S: Final = 30.0

Limit = Annotated[int, Query(ge=1, le=200)]
Before = Annotated[int | None, Query(ge=1, le=_MAX_SEQ)]


def _address(v: str | None) -> str | None:
    if v is None:
        return None
    if not ADDRESS_RE.fullmatch(v):
        raise HTTPException(400, "not an address")
    return checksum(v)


def _need_address(v: str) -> str:
    out = _address(v)
    assert out is not None  # noqa: S101  (v is a str)
    return out


def as_of(s: State) -> dict[str, Any]:
    return {"block": s.tip_number, "hash": s.tip_hash or None, "time": s.tip_time, "head": s.head_number}


def event_view(r: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "seq": r["seq"],
        "block": r["block_number"],
        "blockHash": r["block_hash"],
        "time": r["block_time"],
        "tx": r["tx_hash"],
        "logIndex": r["log_index"],
        "address": r["address"],
        "contract": r["contract"],
        "name": r["name"],
        "args": r["args"],
    }


def rollback_view(r: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "seq": r["seq"],
        "toBlock": r["to_block"],
        "fromBlock": r["from_block"],
        "events": r["events"],
        "reason": r["reason"],
    }


def _units(v: Any) -> str | None:
    """Integer base units as a decimal string (`str(Decimal)` would print 250000 as 2.5E+5)."""
    return None if v is None else str(int(v))


def job_view(r: Row) -> dict[str, Any]:
    def s(key: str) -> str | None:
        return _units(r[key])

    return {
        "seq": r["seq"],
        "marketplace": r["marketplace"],
        "jobId": s("job_id"),
        "status": r["status"],
        "buyer": r["buyer"],
        "provider": r["provider"],
        "modelId": r["model_id"],
        "inputHash": r["input_hash"],
        "outputHash": r["output_hash"],
        "price": s("price"),
        "collateral": s("collateral"),
        "providerAmount": s("provider_amount"),
        "fee": s("fee"),
        "deadline": r["deadline"],
        "finalizeAfter": r["finalize_after"],
        "challenger": r["challenger"],
        "bond": s("bond"),
        "verdictDeadline": r["verdict_deadline"],
        "slashedAmount": s("slashed_amount"),
        "createdAt": r["created_at"],
        "createdTx": r["created_tx"],
        "updatedAt": r["updated_at"],
        "lastTx": r["last_tx"],
    }


def account_view(r: Row) -> dict[str, Any]:
    return {
        "seq": r["seq"],
        "account": r["account"],
        "factory": r["factory"],
        "paused": r["paused"],
        "pausedChangedAt": r["paused_changed_at"],
        "createdAt": r["created_at"],
        "createdBlock": r["created_block"],
        "createdTx": r["created_tx"],
    }


def session_state(r: Row, *, paused: bool, now: int) -> str:
    """What the validator would say at `now`; a pause blocks the account, so it is reported first."""
    if r["revoked"] or r["uninstalled"]:
        return "revoked"
    if now > r["valid_until"]:
        return "expired"
    if now < r["valid_after"]:
        return "scheduled"
    return "suspended" if paused else "active"


def session_view(r: Row, *, paused: bool, now: int) -> dict[str, Any]:
    return {
        "signer": r["signer"],
        "validator": r["validator"],
        "sessionId": r["session_id"],
        "state": session_state(r, paused=paused, now=now),
        "config": r["config"],
        "enabledAt": r["enabled_at"],
        "enabledTx": r["enabled_tx"],
    }


def provider_view(r: Row) -> dict[str, Any]:
    keys = ("jobs", "finalized", "slashed", "reclaimed")
    return {
        "marketplace": r["marketplace"],
        "provider": r["provider"],
        "signer": r["signer"],
        "active": r["active"],
        **{k: r[k] for k in keys},
        "earned": _units(r["earned"]),
        "slashedAmount": _units(r["slashed_amount"]),
        "registeredAt": r["registered_at"],
    }


def create_app(
    store: Store, indexer: Indexer, *, max_streams: int = 100, heartbeat_s: float = 10.0
) -> FastAPI:
    app = FastAPI(title="AgentRail indexer", docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(NotIndexedError)
    async def not_indexed(_: Request, e: NotIndexedError) -> JSONResponse:
        return JSONResponse({"detail": str(e)}, status_code=503)

    _reads(app, store)
    _stream(app, store, indexer, max_streams, heartbeat_s)
    _ops(app, store, indexer)
    return app


def _reads(app: FastAPI, store: Store) -> None:
    @app.get("/v1/status")
    async def status() -> dict[str, Any]:
        async with store.snapshot() as s:
            last = await s.last_rollback()
            return {
                "chainId": store.chain_id,
                "asOf": as_of(s.state),
                "lag": s.state.lag,
                "startBlock": s.state.start_block,
                "cursor": await s.cursor(),
                "lastRollback": None if last is None else rollback_view(last),
            }

    @app.get("/v1/accounts")
    async def accounts(limit: Limit = 50, before: Before = None) -> dict[str, Any]:
        async with store.snapshot() as s:
            rows = await s.accounts(limit=limit, before=before)
            return {"asOf": as_of(s.state), "accounts": [account_view(r) for r in rows]}

    @app.get("/v1/accounts/{address}")
    async def account(address: str) -> dict[str, Any]:
        a = _need_address(address)
        async with store.snapshot() as s:
            row = await s.account(a)
            if row is None:
                raise HTTPException(404, "not an AgentRail account of this factory")
            now = s.state.tip_time
            sessions = [session_view(r, paused=row["paused"], now=now) for r in await s.sessions(a)]
            caps = [{k: r[k] for k in ("asset", "cap", "hook")} for r in await s.caps(a)]
            return {"asOf": as_of(s.state), **account_view(row), "sessions": sessions, "caps": caps}

    @app.get("/v1/jobs")
    async def jobs(  # noqa: PLR0917  (query parameters)
        limit: Limit = 50,
        before: Before = None,
        marketplace: str | None = None,
        buyer: str | None = None,
        provider: str | None = None,
        status: Status | None = None,
    ) -> dict[str, Any]:
        where = {
            "marketplace": _address(marketplace),
            "buyer": _address(buyer),
            "provider": _address(provider),
        }
        async with store.snapshot() as s:
            rows = await s.jobs(limit=limit, before=before, status=status, **where)
            return {"asOf": as_of(s.state), "jobs": [job_view(r) for r in rows]}

    @app.get("/v1/jobs/{marketplace}/{job_id}")
    async def job(marketplace: str, job_id: str) -> dict[str, Any]:
        m = _need_address(marketplace)
        if not (job_id.isascii() and job_id.isdigit()) or int(job_id[:80]) >= 1 << 256:
            raise HTTPException(400, "not a job id")
        async with store.snapshot() as s:
            row = await s.job(m, int(job_id))
            if row is None:
                raise HTTPException(404, "unknown job")
            timeline = [event_view(e) for e in await s.job_events(m, int(job_id))]
            return {"asOf": as_of(s.state), **job_view(row), "events": timeline}

    @app.get("/v1/providers")
    async def providers(limit: Limit = 50) -> dict[str, Any]:
        async with store.snapshot() as s:
            rows = await s.providers(limit=limit)
            return {"asOf": as_of(s.state), "providers": [provider_view(r) for r in rows]}

    @app.get("/v1/events")
    async def events(
        limit: Limit = 50,
        before: Before = None,
        party: str | None = None,
        contract: str | None = None,
        name: str | None = None,
    ) -> dict[str, Any]:
        p = _address(party)
        async with store.snapshot() as s:
            rows = await s.events(limit=limit, before=before, party=p, contract=contract, name=name)
            # `cursor`: open /v1/stream?after=cursor to continue from this answer without a gap
            return {
                "asOf": as_of(s.state),
                "cursor": await s.cursor(),
                "events": [event_view(r) for r in rows],
            }


def _sse(event: str, seq: int, data: Mapping[str, Any]) -> str:
    return f"id: {seq}\nevent: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


async def follow(
    store: Store,
    indexer: Indexer,
    after: int | None,
    *,
    party: str | None = None,
    contract: str | None = None,
    heartbeat_s: float = 10.0,
) -> AsyncIterator[str]:
    """`event`, `rollback` (drop everything above `toBlock`) and `tip` messages, in order, from `after` on."""
    seen: tuple[int, str] | None = None
    while True:
        changed = indexer.changed  # taken before reading: a write during the read is not missed
        async with store.snapshot() as s:
            newest = await s.cursor()
            if after is None:
                after = newest
            lost = after > newest
            if lost:
                after = 0  # the database was recreated: the client starts over
            rows = await s.feed(after, _BATCH, party=party, contract=contract)
            tip = as_of(s.state)
        if lost:
            yield _sse(
                "rollback", 0, {"seq": 0, "toBlock": -1, "fromBlock": -1, "events": 0, "reason": "reset"}
            )
        for r in rows:
            after = int(r["seq"])
            view = event_view if r["kind"] == "event" else rollback_view
            yield _sse(r["kind"], after, view(r["body"]))
        if len(rows) == _BATCH:
            continue
        after = max(after, newest)
        if seen != (tip["block"], tip["hash"]):
            seen = (tip["block"], tip["hash"])
            yield _sse("tip", after, tip)
        try:
            await asyncio.wait_for(changed.wait(), heartbeat_s)
        except TimeoutError:
            yield ": keep-alive\n\n"


def _stream(app: FastAPI, store: Store, indexer: Indexer, max_streams: int, heartbeat_s: float) -> None:
    free = asyncio.Semaphore(max_streams)

    @app.get("/v1/stream")
    async def stream(
        after: Annotated[int | None, Query(ge=0, le=_MAX_SEQ)] = None,
        party: str | None = None,
        contract: str | None = None,
        last_event_id: Annotated[str | None, Header()] = None,
    ) -> StreamingResponse:
        p = _address(party)
        if last_event_id is not None:  # a browser reconnecting: its own position wins over the URL
            if (
                not (last_event_id.isascii() and last_event_id.isdigit())
                or int(last_event_id[:20]) > _MAX_SEQ
            ):
                raise HTTPException(400, "bad Last-Event-ID")
            after = int(last_event_id)
        if free.locked():
            raise HTTPException(503, "too many streams")

        async def body() -> AsyncIterator[str]:
            async with free:
                async for m in follow(
                    store, indexer, after, party=p, contract=contract, heartbeat_s=heartbeat_s
                ):
                    yield m

        headers = {"cache-control": "no-store", "x-accel-buffering": "no"}
        return StreamingResponse(body(), media_type="text/event-stream", headers=headers)


def _ops(app: FastAPI, store: Store, indexer: Indexer) -> None:
    @app.get("/health")
    async def health() -> JSONResponse:
        """Healthy: the last step succeeded recently. `synced` says whether the index has caught up."""
        last = indexer.last_ok
        fresh = last is not None and asyncio.get_running_loop().time() - last < STALE_S
        try:
            state = await store.state()
        except Exception:
            state, fresh = None, False
        body = {
            "ok": fresh,
            "chainId": store.chain_id,
            "block": None if state is None else state.tip_number,
            "synced": state is not None and state.lag <= 1,
        }
        return JSONResponse(body, status_code=200 if fresh else 503)

    @app.get("/metrics")
    async def metrics() -> PlainTextResponse:
        return PlainTextResponse(indexer.metrics.registry.render(), media_type="text/plain; version=0.0.4")
