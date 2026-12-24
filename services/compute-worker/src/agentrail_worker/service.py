"""Worker core (ADR-045), independent of HTTP: quotes, job intake, inference + receipts, settlement.

Trust: the buyer's HTTP input is checked against the on-chain job (provider, status, deadline, model,
inputHash) before anything runs; the job's inputs are the only thing the sandbox sees. A receipt is submitted
only for the output of the model the job names. Because inference is deterministic, a job whose receipt is
already on-chain (crash after the transaction) is recovered by re-running it and checking the output hash
against the chain.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Final, Protocol

import httpx
from redis.exceptions import RedisError

from agentrail_shared.compute import (
    Job,
    Provider,
    Quote,
    SignedQuote,
    Status,
    finalize_data,
    input_hash,
    output_hash,
    quote_digest,
    receipt_digest,
    sign_digest,
    submit_receipt_data,
)
from agentrail_shared.disputes import Disputes
from agentrail_shared.evm import Receipt, checksum, same_address, to_hex
from agentrail_worker.jobs import JobState, JobStore
from agentrail_worker.models import Model
from agentrail_worker.queue import Delivery, JobQueue
from agentrail_worker.tx import TxError

log = logging.getLogger("agentrail.worker")

Infer = Callable[[Model, bytes], Awaitable[bytes]]

OUTAGE: Final = (httpx.HTTPError, RedisError, OSError)
"""The node or Redis is away: not the job's fault, so it uses up no attempt (ADR-056)."""
CONSUMER_RETRY_S: Final = 1.0
REORG_WATCH_S: Final = 120
"""A finalized job is looked at once more after this (chain time): a reorg may have dropped the
transaction."""


class Chain(Protocol):
    async def now(self) -> int: ...
    async def job(self, job_id: int) -> Job: ...
    async def provider(self, address: str) -> Provider: ...


class Sender(Protocol):
    address: str

    async def send(self, to: str, data: bytes) -> Receipt: ...


class RefusedError(Exception):
    """A request the worker will not serve (HTTP 4xx); the message is safe to return."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class WorkerConfig:
    chain_id: int
    marketplace: str
    provider: str
    prices: dict[str, int]
    quote_ttl_s: int
    job_ttl_s: int


class Worker:
    def __init__(
        self,
        cfg: WorkerConfig,
        *,
        models: dict[str, Model],
        signer_key: bytes,
        chain: Chain,
        sender: Sender,
        queue: JobQueue,
        store: JobStore,
        infer: Infer,
        disputes: Disputes,
    ) -> None:
        missing = set(cfg.prices) - set(models)
        if missing:
            raise ValueError(f"priced models not in the manifest: {sorted(missing)}")
        self.cfg = cfg
        self._models = {name: m for name, m in models.items() if name in cfg.prices}
        self._by_id = {m.model_id: m for m in self._models.values()}
        self._key = signer_key
        self._chain = chain
        self._sender = sender
        self.queue = queue
        self.store = store
        self._infer = infer
        self._disputes = disputes

    # ----------------------------------------------------------------- catalog and quotes

    def catalog(self) -> list[dict[str, object]]:
        return [
            {
                "name": m.name,
                "modelId": m.model_id_hex,
                "price": self.cfg.prices[m.name],
                "maxInputBytes": m.max_input_bytes,
                "sha256": m.sha256,
            }
            for m in self._models.values()
        ]

    async def quote(self, buyer: str, model_name: str, data: bytes) -> SignedQuote:
        model = self._models.get(model_name)
        if model is None:
            raise RefusedError(404, f"unknown model {model_name!r}")
        if not data or len(data) > model.max_input_bytes:
            raise RefusedError(413, f"input must be 1..{model.max_input_bytes} bytes")
        p = await self._chain.provider(self.cfg.provider)
        if not p.active:
            raise RefusedError(503, "provider inactive")
        now = await self._chain.now()
        q = Quote(
            provider=self.cfg.provider,
            buyer=checksum(buyer),
            model_id=model.model_id_hex,
            input_hash=to_hex(input_hash(data)),
            price=self.cfg.prices[model.name],
            deadline=now + self.cfg.job_ttl_s,
            expiry=now + self.cfg.quote_ttl_s,
            nonce=secrets.randbits(256),
        )
        sig = sign_digest(self._key, quote_digest(q, self.cfg.chain_id, self.cfg.marketplace))
        return SignedQuote(quote=q, signature=to_hex(sig))

    # ----------------------------------------------------------------- intake

    async def accept(self, job_id: int, data: bytes) -> JobState:
        """Check the on-chain job against the posted input, then queue it (idempotent)."""
        job = await self._chain.job(job_id)
        if job.status is Status.NONE or not same_address(job.provider, self.cfg.provider):
            raise RefusedError(404, "no such job for this provider")
        model = self._by_id.get(job.model_id)
        if model is None:
            raise RefusedError(422, "job names a model this worker does not run")
        if input_hash(data) != job.input_hash:
            raise RefusedError(422, "input does not match the job's inputHash")
        rec = await self.store.get(job_id)
        # A result without a receipt on-chain is from before a reorg, perhaps of another job with this id.
        stale = (
            rec is not None
            and rec.state in (JobState.SUBMITTED, JobState.FINALIZED)
            and job.status is Status.CREATED
        )
        if rec is not None and not stale:
            return rec.state
        if job.status is not Status.CREATED:
            raise RefusedError(409, f"job is {job.status.name.lower()}")
        now = await self._chain.now()
        if now >= job.deadline:
            raise RefusedError(409, "job deadline passed")
        ttl = job.deadline - now + 60
        if stale:
            log.warning("job %s: the chain does not know its stored result, running it again", job_id)
            await self.store.forget(job_id)
        await self.store.put_input(job_id, data, ttl)
        await self.store.update(job_id, JobState.QUEUED)
        if stale:
            await self.queue.requeue(job_id)
        else:
            await self.queue.enqueue(job_id, ttl)
        return JobState.QUEUED

    # ----------------------------------------------------------------- execution

    async def consume(self, consumer: str, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self._consume_one(consumer)
            except Exception as e:  # Redis is away: the entry stays pending and is taken over later
                log.warning("consumer %s: %s, trying again", consumer, type(e).__name__)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), CONSUMER_RETRY_S)

    async def _consume_one(self, consumer: str) -> None:
        await self.queue.heartbeat(consumer)
        d = await self.queue.next(consumer, block_ms=1_000)
        if d is None:
            return
        touch = asyncio.create_task(self._keep_alive(consumer, d))
        try:
            await self.handle(d)
        finally:
            touch.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await touch

    async def _keep_alive(self, consumer: str, d: Delivery) -> None:
        interval = max(self.queue.claim_idle_ms / 3000, 0.2)
        while True:
            await asyncio.sleep(interval)
            with contextlib.suppress(RedisError, OSError):
                await self.queue.touch(consumer, d.entry_id)
                await self.queue.heartbeat(consumer)

    async def handle(self, d: Delivery) -> None:
        """Run one delivery to a terminal outcome for this attempt; ack unless it should be retried."""
        try:
            await self.run(d.job_id)
        except Exception as e:
            log.warning("job %s attempt %s failed: %s", d.job_id, d.deliveries, type(e).__name__)
            if d.deliveries < self.queue.max_deliveries or isinstance(e, OUTAGE):
                return  # left pending: retried after claim_idle_ms; `run` gives up at the job's deadline
            await self.store.update(d.job_id, JobState.FAILED, error=f"gave up after {d.deliveries} attempts")
        await self.queue.ack(d.entry_id)

    async def run(self, job_id: int) -> None:
        job = await self._chain.job(job_id)
        model = self._by_id.get(job.model_id)
        data = await self.store.input(job_id)
        if model is None or data is None or input_hash(data) != job.input_hash:
            await self.store.update(job_id, JobState.FAILED, error="input or model unavailable")
            return
        if job.status not in (Status.CREATED, Status.SUBMITTED):
            await self.store.update(job_id, JobState.FAILED, error=f"job is {job.status.name.lower()}")
            return
        if job.status is Status.CREATED and await self._chain.now() >= job.deadline:
            await self.store.update(job_id, JobState.FAILED, error="deadline passed before execution")
            return
        await self.store.update(job_id, JobState.RUNNING)
        output = await self._infer(model, data)
        out_h = output_hash(output)
        if job.status is Status.SUBMITTED:  # recovery: receipt already on-chain
            if out_h != job.output_hash:
                await self.store.update(
                    job_id, JobState.FAILED, error="on-chain outputHash differs from re-run"
                )
                return
            await self.store.update(job_id, JobState.SUBMITTED, output=output, output_hash=to_hex(out_h))
            await self._schedule_settle(job_id, job.finalize_after)
            return
        digest = receipt_digest(
            job_id,
            job.model_id,
            job.input_hash,
            out_h,
            chain_id=self.cfg.chain_id,
            marketplace=self.cfg.marketplace,
        )
        receipt = await self._sender.send(
            self.cfg.marketplace, submit_receipt_data(job_id, out_h, sign_digest(self._key, digest))
        )
        after = (await self._chain.job(job_id)).finalize_after
        await self.store.update(
            job_id,
            JobState.SUBMITTED,
            output=output,
            output_hash=to_hex(out_h),
            receipt_tx=receipt.transaction_hash,
        )
        await self._schedule_settle(job_id, after)

    async def _schedule_settle(self, job_id: int, finalize_after: int) -> None:
        # a challenge can come until finalize_after, its verdict up to verdict_window later
        window = await self._disputes.verdict_window()
        await self.store.keep_input(job_id, finalize_after - await self._chain.now() + window + 60)
        await self.store.schedule_finalize(job_id, finalize_after)

    # ----------------------------------------------------------------- settlement

    async def settle_once(self) -> list[int]:
        """One round over the unsettled jobs: finalize those whose challenge window closed (chain time),
        defend the challenged ones (ADR-048) and redo what a reorg dropped (ADR-056). Returns the finalized
        ids."""
        done: list[int] = []
        now = await self._chain.now()
        for job_id, look_at in await self.store.scheduled():
            try:
                if await self._settle_job(job_id, now, due=now >= look_at):
                    done.append(job_id)
            except Exception as e:  # one stuck job must not hold up the others
                log.warning("settling job %s failed: %s", job_id, type(e).__name__)
        return done

    async def _settle_job(self, job_id: int, now: int, *, due: bool) -> bool:
        """True if this call finalized the job."""
        job = await self._chain.job(job_id)
        data: bytes | None = None
        if job.status is Status.SUBMITTED:
            if now >= job.finalize_after:
                data = finalize_data(job_id)
        elif job.status is Status.CHALLENGED:
            data = await self._disputes.next_step(
                job_id, job, await self.store.input(job_id), only_if_honest=True
            )
        else:
            await self._follow(job_id, job.status, now, due=due)
        if data is None:
            return False
        try:
            receipt = await self._sender.send(self.cfg.marketplace, data)
        except TxError:
            return False  # lost a race, or chain time not there yet in the node's view: re-read next round
        await self._finalized(job_id, now, finalize_tx=receipt.transaction_hash)
        return True

    async def _follow(self, job_id: int, status: Status, now: int, *, due: bool) -> None:
        """Nothing to send: take over what the chain says about the job."""
        if status is Status.CREATED:  # a reorg dropped the receipt: run the job again
            log.warning("job %s: its receipt is gone from the chain, sending it again", job_id)
            await self.queue.requeue(job_id)
        elif status is Status.FINALIZED:
            rec = await self.store.get(job_id)
            if rec is None or rec.state is not JobState.FINALIZED:  # someone else finalized it
                return await self._finalized(job_id, now)
            if not due:
                return None
        elif status is Status.SLASHED:
            log.error("job %s: slashed, the provider is now inactive", job_id)
            await self.store.update(job_id, JobState.FAILED, error="slashed: receipt disproven")
        await self.store.unschedule(job_id)
        return None

    async def _finalized(self, job_id: int, now: int, **fields: str) -> None:
        await self.store.update(job_id, JobState.FINALIZED, **fields)
        await self.store.schedule_finalize(job_id, now + REORG_WATCH_S)

    async def settle(self, stop: asyncio.Event, interval_s: float) -> None:
        while not stop.is_set():
            try:
                await self.settle_once()
            except Exception as e:
                log.warning("settle round failed: %s", type(e).__name__)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=interval_s)
