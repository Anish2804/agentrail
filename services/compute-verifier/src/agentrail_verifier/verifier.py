"""Verifier core (ADR-048): re-run a challenged job and sign the output hash it really has.

Stateless. The input can come from anyone because it must hash to the job's on-chain inputHash. A verifier
signs only for a job that is Challenged now and before its verdict deadline: re-running costs CPU, and the
challenger's bond is what pays for abuse. It signs whatever it computed, for or against the provider, and
nothing on error.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from typing import Final

from eth_account import Account

from agentrail_shared.compute import Status, attestation_digest, input_hash, output_hash, sign_digest
from agentrail_shared.disputes import Attestation, DisputeChain
from agentrail_shared.evm import checksum, same_address, to_hex
from agentrail_worker.cheat import Infer
from agentrail_worker.models import Model
from agentrail_worker.service import RefusedError

CACHE_SIZE: Final = 1024


class Verifier:
    def __init__(
        self,
        *,
        key: bytes,
        chain: DisputeChain,
        chain_id: int,
        marketplace: str,
        models: dict[str, Model],
        infer: Infer,
    ) -> None:
        self._key = key
        self.address: str = checksum(Account.from_key(key).address)
        self._chain = chain
        self._chain_id = chain_id
        self._market = marketplace
        self._by_id = {m.model_id: m for m in models.values()}
        self._infer = infer
        self._cache: OrderedDict[tuple[bytes, bytes], bytes] = OrderedDict()
        self._one_at_a_time = asyncio.Lock()  # repeated requests wait for the first run, then hit the cache

    async def attest(self, job_id: int, data: bytes) -> Attestation:
        job = await self._chain.job(job_id)
        if job.status is not Status.CHALLENGED:
            raise RefusedError(409, f"job is {job.status.name.lower()}, not challenged")
        if input_hash(data) != job.input_hash:
            raise RefusedError(422, "input does not match the job's inputHash")
        model = self._by_id.get(job.model_id)
        if model is None:
            raise RefusedError(422, "job names a model this verifier does not run")
        if await self._chain.now() > (await self._chain.challenge(job_id)).verdict_deadline:
            raise RefusedError(409, "verdict deadline passed")
        if same_address(job.provider, self.address) or same_address(
            (await self._chain.provider(job.provider)).signer, self.address
        ):
            raise RefusedError(403, "a verifier may not judge its own job")
        out_h = await self._run(model, data)
        digest = attestation_digest(
            job_id, job.output_hash, out_h, chain_id=self._chain_id, marketplace=self._market
        )
        return Attestation(
            verifier=self.address,
            output_hash=to_hex(out_h),
            signature=to_hex(sign_digest(self._key, digest)),
        )

    async def _run(self, model: Model, data: bytes) -> bytes:
        key = (model.model_id, input_hash(data))
        async with self._one_at_a_time:
            got = self._cache.get(key)
            if got is None:
                got = output_hash(await self._infer(model, data))
                self._cache[key] = got
                if len(self._cache) > CACHE_SIZE:
                    self._cache.popitem(last=False)
            return got
