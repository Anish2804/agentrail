"""Challenger bot (ADR-048): re-runs a random share of the jobs it hears about, challenges wrong receipts.

Buyers post a job's input (`auditors` of the compute mandate). The bot waits for the receipt, re-runs the
model, and on a different output posts the bond, collects verifier attestations and settles. It earns
`slashRewardBps` of the slashed collateral, and loses its bond if the verifiers side with the provider, so
it never challenges when its own re-run failed.

The sampling decision is secret until the job is settled (`public_view`): a provider that could learn
"skipped" before sending its receipt would cheat exactly there. It is also made once per job, so asking
again cannot re-roll it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from agentrail_shared.compute import Job, Status, approve_data, challenge_data, input_hash, output_hash
from agentrail_shared.disputes import DisputeChain, Disputes
from agentrail_shared.evm import Receipt, same_address, to_hex
from agentrail_verifier.store import AuditState, AuditStore
from agentrail_worker.cheat import Infer
from agentrail_worker.models import Model
from agentrail_worker.service import RefusedError
from agentrail_worker.tx import TxError

log = logging.getLogger("agentrail.challenger")
SETTLED = (Status.FINALIZED, Status.RECLAIMED, Status.SLASHED)


class ChallengerChain(DisputeChain, Protocol):
    async def challenge_bond(self, job_id: int) -> int: ...
    async def claimable(self, account: str) -> int: ...
    async def token(self) -> str: ...
    async def token_balance(self, account: str) -> int: ...
    async def token_allowance(self, owner: str) -> int: ...


class Sender(Protocol):
    address: str

    async def send(self, to: str, data: bytes) -> Receipt: ...


@dataclass(frozen=True)
class ChallengerConfig:
    marketplace: str
    sample_rate: float
    max_bond: int  # never put more than this at stake on one job


def _terms(job: Job) -> str:
    """What was fixed when the job was created; nothing in it changes during the job's life."""
    fixed = (job.buyer, job.provider, job.model_id.hex(), job.input_hash.hex(), job.price, job.deadline)
    return "|".join(str(x).lower() for x in fixed)


class Challenger:
    def __init__(
        self,
        cfg: ChallengerConfig,
        *,
        chain: ChallengerChain,
        sender: Sender,
        store: AuditStore,
        disputes: Disputes,
        models: dict[str, Model],
        infer: Infer,
        rand: Callable[[], float],
    ) -> None:
        self.cfg = cfg
        self._chain = chain
        self._sender = sender
        self.store = store
        self._disputes = disputes
        self._by_id = {m.model_id: m for m in models.values()}
        self._infer = infer
        self._rand = rand

    # ----------------------------------------------------------------- intake

    async def accept(self, job_id: int, data: bytes) -> None:
        """Take a job to audit (idempotent). The answer never says whether it was sampled."""
        job = await self._chain.job(job_id)
        if job.status is Status.NONE:
            raise RefusedError(404, "no such job")
        if input_hash(data) != job.input_hash:
            raise RefusedError(422, "input does not match the job's inputHash")
        if job.model_id not in self._by_id:
            raise RefusedError(422, "job names a model this challenger does not run")
        if job.status not in (Status.CREATED, Status.SUBMITTED):
            raise RefusedError(409, f"job is {job.status.name.lower()}")
        sampled = self._rand() < self.cfg.sample_rate
        state = AuditState.PENDING if sampled else AuditState.SKIPPED
        await self.store.open(job_id, _terms(job), state, data)

    async def public_view(self, job_id: int) -> dict[str, Any] | None:
        rec = await self.store.get(job_id)
        if rec is None:
            return None
        job = await self._chain.job(job_id)
        if job.status not in (*SETTLED, Status.CHALLENGED):
            return {"jobId": job_id, "state": "accepted"}
        return {
            "jobId": job_id,
            "state": rec.state.value,
            "expectedOutputHash": rec.expected,
            "challengeTx": rec.challenge_tx,
            "settleTx": rec.settle_tx,
            "note": rec.note,
        }

    # ----------------------------------------------------------------- audit loop

    async def run(self, stop: asyncio.Event, interval_s: float) -> None:
        while not stop.is_set():
            try:
                await self.tick()
            except Exception as e:
                log.warning("audit round failed: %s", type(e).__name__)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=interval_s)

    async def tick(self) -> None:
        for job_id in await self.store.open_jobs():
            try:
                await self._advance(job_id)
            except Exception as e:  # retried next round; never a reason to challenge
                log.warning("audit of job %s failed: %s", job_id, type(e).__name__)

    async def _advance(self, job_id: int) -> None:
        job = await self._chain.job(job_id)
        match job.status:
            case Status.CREATED:
                if await self._chain.now() > job.deadline:
                    await self.store.update(job_id, AuditState.CLOSED, done=True, note="no receipt in time")
            case Status.SUBMITTED:
                await self._audit(job_id, job)
            case Status.CHALLENGED:
                await self._settle(job_id, job)
            case _:
                await self._close(job_id, job)

    async def _audit(self, job_id: int, job: Job) -> None:
        if await self._chain.now() >= job.finalize_after:
            await self.store.update(job_id, AuditState.CLOSED, done=True, note="challenge window closed")
            return
        data = await self.store.input(job_id)
        if data is None:
            await self.store.update(job_id, AuditState.CLOSED, done=True, note="input expired")
            return
        expected = output_hash(await self._infer(self._by_id[job.model_id], data))
        if expected == job.output_hash:
            await self.store.update(job_id, AuditState.PASSED, done=True, expected=to_hex(expected))
            return
        log.warning("job %s: receipt is wrong, challenging provider %s", job_id, job.provider)
        bond = await self._chain.challenge_bond(job_id)
        if bond > self.cfg.max_bond:
            log.error("job %s: bond %s exceeds the configured maximum", job_id, bond)
            await self.store.update(
                job_id, AuditState.CLOSED, done=True, expected=to_hex(expected), note="bond over the maximum"
            )
            return
        await self._fund(bond)
        try:
            tx = await self._sender.send(self.cfg.marketplace, challenge_data(job_id))
        except TxError as e:
            log.warning("job %s: challenge not sent (%s)", job_id, e)
            return  # e.g. someone else challenged first: the next round reads the new status
        await self.store.update(
            job_id, AuditState.CHALLENGED, expected=to_hex(expected), challenge_tx=tx.transaction_hash
        )
        await self._settle(job_id, await self._chain.job(job_id))

    async def _fund(self, bond: int) -> None:
        """Approve exactly what the marketplace will pull: the bond less our credit there."""
        me = self._sender.address
        need = max(bond - await self._chain.claimable(me), 0)
        if need == 0 or await self._chain.token_allowance(me) >= need:
            return
        balance = await self._chain.token_balance(me)
        if balance < need:
            log.error("cannot fund a bond of %s: balance %s", bond, balance)
            raise TxError("insufficient balance for the bond")
        await self._sender.send(await self._chain.token(), approve_data(self.cfg.marketplace, need))

    async def _settle(self, job_id: int, job: Job) -> None:
        if job.status is not Status.CHALLENGED:
            return
        data = await self._disputes.next_step(job_id, job, await self.store.input(job_id))
        if data is None:
            return  # no quorum yet
        try:
            tx = await self._sender.send(self.cfg.marketplace, data)
        except TxError:
            return  # someone else settled it: the next round reads the outcome
        await self._close(job_id, await self._chain.job(job_id), settle_tx=tx.transaction_hash)

    async def _close(self, job_id: int, job: Job, **fields: str) -> None:
        """Record how a settled job ended for us (our challenge may predate a crash: ask the chain)."""
        c = await self._chain.challenge(job_id)
        if not same_address(c.challenger, self._sender.address):
            state, fields = AuditState.CLOSED, {**fields, "note": f"job {job.status.name.lower()}"}
        elif job.status is Status.SLASHED:
            state = AuditState.SLASHED
        else:
            state = AuditState.NOT_UPHELD
            log.error("job %s: our challenge was not upheld", job_id)
        await self.store.update(job_id, state, done=True, **fields)
