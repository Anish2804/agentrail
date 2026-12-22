"""Settling a challenged compute job off-chain (ADR-048): ask verifiers, form a verdict, build the call.

Used by both sides of a dispute: the challenger bot relays any verdict, the worker relays only one that
clears it. Everything a verifier returns is checked here before a transaction is built (signature over the
job's attestation digest, current verifier, not the provider or its signer), so one bad verifier cannot make
`resolveChallenge` revert. Verifiers with contract signatures (ERC-1271) work on-chain but not here: EOAs
only.
"""

from __future__ import annotations

import asyncio
import base64
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic.alias_generators import to_camel

from agentrail_shared.compute import (
    Challenge,
    DisputeParams,
    Job,
    Provider,
    attestation_digest,
    expire_challenge_data,
    resolve_challenge_data,
)
from agentrail_shared.evm import checksum, hex_to_bytes, recover_digest, same_address

log = logging.getLogger("agentrail.disputes")
HTTP_OK = 200


class Attestation(BaseModel):
    """A verifier's answer: the output hash it got, signed (EIP-712 `Attestation`)."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, frozen=True, extra="forbid")

    verifier: str = Field(pattern=r"^0x[0-9a-fA-F]{40}$")
    output_hash: str = Field(pattern=r"^0x[0-9a-f]{64}$")
    signature: str = Field(pattern=r"^0x[0-9a-fA-F]{130}$")


@dataclass(frozen=True)
class Verdict:
    output_hash: bytes
    verifiers: tuple[str, ...]  # strictly ascending, as the contract requires
    signatures: tuple[bytes, ...]


class DisputeChain(Protocol):
    async def now(self) -> int: ...
    async def job(self, job_id: int) -> Job: ...
    async def provider(self, address: str) -> Provider: ...
    async def dispute_params(self) -> DisputeParams: ...
    async def challenge(self, job_id: int) -> Challenge: ...
    async def is_verifier(self, account: str) -> bool: ...


def form_verdict(attestations: Sequence[Attestation], threshold: int) -> Verdict | None:
    """The output hash at least `threshold` distinct verifiers agree on, or None."""
    groups: dict[str, dict[str, Attestation]] = {}
    for a in attestations:
        groups.setdefault(a.output_hash, {})[a.verifier.lower()] = a
    for output_h, by_verifier in groups.items():
        if len(by_verifier) >= threshold:
            order = sorted(by_verifier, key=lambda v: int(v, 16))
            return Verdict(
                hex_to_bytes(output_h),
                tuple(checksum(v) for v in order),
                tuple(hex_to_bytes(by_verifier[v].signature) for v in order),
            )
    return None


class Disputes:
    def __init__(
        self,
        chain: DisputeChain,
        http: httpx.AsyncClient,
        verifier_urls: Sequence[str],
        *,
        chain_id: int,
        marketplace: str,
    ) -> None:
        self._chain = chain
        self._http = http
        self.urls = tuple(u.rstrip("/") for u in verifier_urls)
        self._chain_id = chain_id
        self._market = marketplace

    async def verdict_window(self) -> int:
        return (await self._chain.dispute_params()).verdict_window

    async def next_step(
        self, job_id: int, job: Job, data: bytes | None, *, only_if_honest: bool = False
    ) -> bytes | None:
        """Calldata that settles a Challenged job now, or None (no quorum yet: ask again later).

        `only_if_honest`: relay only a verdict that confirms the receipt (the provider's side).
        """
        c = await self._chain.challenge(job_id)
        if await self._chain.now() > c.verdict_deadline:
            return expire_challenge_data(job_id)
        if data is None or not self.urls:
            return None
        v = await self.collect(job_id, job, data)
        if v is None or (only_if_honest and v.output_hash != job.output_hash):
            return None
        return resolve_challenge_data(job_id, v.output_hash, v.verifiers, v.signatures)

    async def collect(self, job_id: int, job: Job, data: bytes) -> Verdict | None:
        body = {"jobId": job_id, "input": base64.b64encode(data).decode()}
        got = await asyncio.gather(*(self._ask(u, body) for u in self.urls))
        signer = (await self._chain.provider(job.provider)).signer
        valid = [a for a in got if a is not None and await self._valid(a, job_id, job, signer)]
        return form_verdict(valid, (await self._chain.dispute_params()).threshold)

    async def _ask(self, url: str, body: dict[str, object]) -> Attestation | None:
        try:
            r = await self._http.post(f"{url}/v1/attestations", json=body)
            if r.status_code != HTTP_OK:
                log.warning("verifier %s: HTTP %s", url, r.status_code)
                return None
            return Attestation.model_validate_json(r.content)
        except (httpx.HTTPError, ValidationError) as e:
            log.warning("verifier %s: %s", url, type(e).__name__)
            return None

    async def _valid(self, a: Attestation, job_id: int, job: Job, provider_signer: str) -> bool:
        digest = attestation_digest(
            job_id,
            job.output_hash,
            hex_to_bytes(a.output_hash),
            chain_id=self._chain_id,
            marketplace=self._market,
        )
        ok = (
            same_address(recover_digest(digest, hex_to_bytes(a.signature)) or "", a.verifier)
            and not same_address(a.verifier, job.provider)
            and not same_address(a.verifier, provider_signer)
            and await self._chain.is_verifier(a.verifier)
        )
        if not ok:
            log.warning("job %s: attestation from %s ignored (invalid)", job_id, a.verifier)
        return ok
