"""Resource-server side of x402 v2 over HTTP: `require_x402_payment` installs a middleware that guards priced
routes.

Flow (`authorization`, the spec default): no PAYMENT-SIGNATURE -> 402 + PAYMENT-REQUIRED. With one: the
payload must match this route's own requirements -> facilitator /verify -> replay lock -> handler ->
/settle -> PAYMENT-RESPONSE.

* The facilitator is always sent the SERVER's requirements, never the client's copy.
* Replay lock: one concurrent use per payment (Redis SET NX on the facilitator's paymentId, kept after a
  successful settlement until the authorization expires). Without it two simultaneous requests carrying the
  same payment would both pass /verify (the nonce is unused until settlement) and both get the resource for
  one payment.
* A handler error (status >= 400) is not charged: no settlement, lock released.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Final

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from redis.asyncio import Redis

from agentrail_shared.x402 import errors
from agentrail_shared.x402.codec import (
    PAYMENT_REQUIRED,
    PAYMENT_RESPONSE,
    PAYMENT_SIGNATURE,
    HeaderDecodeError,
    decode_header,
    encode_header,
)
from agentrail_shared.x402.models import (
    FacilitatorRequest,
    PaymentPayload,
    PaymentRequired,
    PaymentRequirements,
    ResourceInfo,
    SettleResponse,
    VerifyResponse,
)

log = logging.getLogger("agentrail.api.x402")
LOCK_PREFIX: Final = "agentrail:api:x402:payment:"
MAX_RESPONSE_BYTES: Final = 1024 * 1024


@dataclass(frozen=True)
class Price:
    """What one call of a route costs: `amount` in the asset's base units (USDC: 6 decimals)."""

    amount: int
    description: str
    mime_type: str = "application/json"
    max_timeout_seconds: int = 60


@dataclass(frozen=True)
class PaywallConfig:
    network: str
    asset: str
    asset_name: str
    asset_version: str
    pay_to: str
    public_base_url: str
    service_name: str = "AgentRail demo API"
    # `exact` asset transfer methods offered, in order of preference (`eip3009` is the spec default)
    transfer_methods: tuple[str, ...] = ("eip3009",)


class FacilitatorClient:
    def __init__(self, base_url: str, api_key: str | None, client: httpx.AsyncClient | None = None) -> None:
        headers = {"authorization": f"Bearer {api_key}"} if api_key else {}
        self._http = client or httpx.AsyncClient(base_url=base_url, timeout=60.0, headers=headers)
        if client is not None:
            self._http.headers.update(headers)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def verify(self, req: FacilitatorRequest) -> VerifyResponse:
        r = await self._http.post("/verify", json=req.wire())
        if r.status_code >= 500:  # noqa: PLR2004
            r.raise_for_status()
        return VerifyResponse.model_validate(r.json())

    async def settle(self, req: FacilitatorRequest) -> SettleResponse:
        r = await self._http.post("/settle", json=req.wire())
        if r.status_code >= 500:  # noqa: PLR2004
            r.raise_for_status()
        return SettleResponse.model_validate(r.json())


def requirements(cfg: PaywallConfig, price: Price, method: str = "eip3009") -> PaymentRequirements:
    extra: dict[str, str] = {"name": cfg.asset_name, "version": cfg.asset_version}
    if method != "eip3009":
        extra["assetTransferMethod"] = method
    return PaymentRequirements(
        scheme="exact",
        network=cfg.network,
        amount=str(price.amount),
        asset=cfg.asset,
        pay_to=cfg.pay_to,
        max_timeout_seconds=price.max_timeout_seconds,
        extra=extra,
    )


def _payment_required(cfg: PaywallConfig, path: str, price: Price, error: str) -> Response:
    body = PaymentRequired(
        error=error,
        resource=ResourceInfo(
            url=cfg.public_base_url.rstrip("/") + path,
            description=price.description,
            mime_type=price.mime_type,
            service_name=cfg.service_name,
        ),
        accepts=[requirements(cfg, price, m) for m in cfg.transfer_methods],
    )
    return JSONResponse({}, status_code=402, headers={PAYMENT_REQUIRED: encode_header(body)})


def _matches(accepted: PaymentRequirements, own: PaymentRequirements) -> bool:
    return (
        accepted.scheme == own.scheme
        and accepted.network == own.network
        and accepted.amount == own.amount
        and accepted.asset.lower() == own.asset.lower()
        and accepted.pay_to.lower() == own.pay_to.lower()
        and accepted.max_timeout_seconds == own.max_timeout_seconds
        and _method(accepted) == _method(own)
    )


def _method(r: PaymentRequirements) -> str:
    return r.extra_str("assetTransferMethod") or "eip3009"


async def _buffer(resp: Response) -> bytes:
    """Read the handler's response (call_next always streams) so it can be withheld if settlement fails."""
    iterator = getattr(resp, "body_iterator", None)
    if iterator is None:
        return bytes(resp.body)
    chunks: list[bytes] = []
    size = 0
    async for chunk in iterator:
        b = chunk if isinstance(chunk, bytes) else str(chunk).encode()
        size += len(b)
        if size > MAX_RESPONSE_BYTES:
            raise ValueError("paid response too large to buffer")
        chunks.append(b)
    return b"".join(chunks)


async def _admit(
    request: Request, cfg: PaywallConfig, price: Price, facilitator: FacilitatorClient
) -> Response | tuple[FacilitatorRequest, str]:
    """Decode, match and /verify the payment: an error response, or the facilitator request and payment id."""
    path = request.url.path
    header = request.headers.get(PAYMENT_SIGNATURE)
    if header is None:
        return _payment_required(cfg, path, price, "PAYMENT-SIGNATURE header is required")
    try:
        payload = decode_header(header, PaymentPayload)
    except HeaderDecodeError as e:
        return JSONResponse({"error": errors.INVALID_PAYLOAD, "detail": str(e)}, status_code=400)
    method = _method(payload.accepted)
    own = requirements(cfg, price, method)
    if (
        payload.x402_version != 2  # noqa: PLR2004
        or method not in cfg.transfer_methods
        or not _matches(payload.accepted, own)
    ):
        return _payment_required(cfg, path, price, errors.REQUIREMENTS_MISMATCH)
    freq = FacilitatorRequest(x402Version=2, payment_payload=payload, payment_requirements=own)
    try:
        verdict = await facilitator.verify(freq)
    except httpx.HTTPError:
        log.exception("facilitator_verify_unreachable")
        return JSONResponse({"error": errors.UNEXPECTED_VERIFY}, status_code=500)
    if not verdict.is_valid:
        return _payment_required(cfg, path, price, verdict.invalid_reason or errors.INVALID_PAYLOAD)
    payment_id = str((verdict.extra or {}).get("paymentId") or "")
    return freq, payment_id or header[-64:]


def _with_body(resp: Response, body: bytes, extra: Mapping[str, str]) -> Response:
    out = Response(body, status_code=resp.status_code, media_type=resp.media_type)
    for k, v in resp.headers.items():
        if k.lower() not in ("content-length", "content-type"):
            out.headers[k] = v
    out.headers.update(extra)
    return out


def require_x402_payment(
    app: FastAPI,
    routes: Mapping[tuple[str, str], Price],
    cfg: PaywallConfig,
    facilitator: FacilitatorClient,
    redis: Redis,
) -> None:
    """Guard `routes` ({(METHOD, path): Price}) on `app` with x402 payments settled through `facilitator`."""

    @app.middleware("http")
    async def x402(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        price = routes.get((request.method, request.url.path))
        if price is None:
            return await call_next(request)
        admitted = await _admit(request, cfg, price, facilitator)
        if isinstance(admitted, Response):
            return admitted
        freq, payment_id = admitted
        lock_key = LOCK_PREFIX + payment_id
        if not await redis.set(lock_key, "inflight", nx=True, ex=price.max_timeout_seconds + 120):
            return _payment_required(cfg, request.url.path, price, errors.NONCE_USED)
        return await _serve_locked(request, call_next, freq, payment_id, lock_key)

    async def _serve_locked(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
        freq: FacilitatorRequest,
        payment_id: str,
        lock_key: str,
    ) -> Response:
        """Run the handler and settle; the lock is kept only when the payment settled (or may still land)."""
        settled = False
        try:
            resp = await call_next(request)
            if resp.status_code >= 400:  # noqa: PLR2004  (not charged)
                return resp
            body = await _buffer(resp)
            try:
                result = await facilitator.settle(freq)
            except httpx.HTTPError:
                log.exception("facilitator_settle_unreachable")
                return JSONResponse({"error": errors.UNEXPECTED_SETTLE}, status_code=500)
            headers = {PAYMENT_RESPONSE: encode_header(result)}
            if not result.success:
                settled = result.error_reason == errors.SETTLEMENT_PENDING  # keep the lock: it may still land
                log.warning("settle_failed", extra={"payment": payment_id, "reason": result.error_reason})
                return JSONResponse({}, status_code=402, headers=headers)
            settled = True
            log.info(
                "paid", extra={"payment": payment_id, "path": request.url.path, "tx": result.transaction}
            )
            return _with_body(resp, body, headers)
        finally:
            if not settled:
                await redis.delete(lock_key)
