"""Facilitator core: /supported, /verify (read-only), /settle (idempotent, exactly one settlement per
payment)."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, Protocol

from agentrail_facilitator.chain import Chain
from agentrail_facilitator.config import Settings
from agentrail_facilitator.events import Events
from agentrail_facilitator.schemes import exact
from agentrail_facilitator.sender import BroadcastUncertainError, OnSigned, SendRejectedError, SentTx
from agentrail_facilitator.store import PaymentRow, Store
from agentrail_shared.evm import Receipt, hex_to_bytes
from agentrail_shared.metrics import Registry
from agentrail_shared.x402 import errors
from agentrail_shared.x402.models import (
    FacilitatorRequest,
    SettleResponse,
    SupportedKind,
    SupportedResponse,
    VerifyResponse,
)

log = logging.getLogger("agentrail.facilitator")
RECEIPT_POLL_S: Final = 0.5


class Node(Protocol):
    """The JSON-RPC calls the facilitator makes outside `Chain` (implemented by
    `agentrail_shared.evm.Rpc`)."""

    async def receipt(self, tx_hash: str) -> Receipt | None: ...
    async def transaction(self, tx_hash: str) -> Mapping[str, Any] | None: ...
    async def block_number(self) -> int: ...
    async def latest_block(self) -> Mapping[str, Any]: ...
    async def block_hash(self, number: int) -> str | None: ...
    async def chain_id(self) -> int: ...
    async def balance(self, address: str) -> int: ...


class Sender(Protocol):
    """Settlement transaction sender (implemented by `TxSender`)."""

    @property
    def address(self) -> str: ...
    async def send(self, to: str, data: bytes, on_signed: OnSigned) -> SentTx: ...
    async def replace(
        self, to: str, data: bytes, *, nonce: int, prev_max_fee: int, prev_priority: int, on_signed: OnSigned
    ) -> SentTx: ...


@dataclass
class Metrics:
    registry: Registry

    def __post_init__(self) -> None:
        r = self.registry
        self.verify = r.counter("agentrail_x402_verify_total", "verify results by reason")
        self.settle = r.counter("agentrail_x402_settle_total", "settle results by outcome")
        self.duplicates = r.counter(
            "agentrail_x402_settle_duplicates_total", "settle calls for a known payment"
        )
        self.txs = r.counter("agentrail_x402_transactions_total", "settlement transactions by kind")
        self.settle_seconds = r.histogram(
            "agentrail_x402_settle_seconds", "settle latency (request to response)"
        )
        self.reconciled = r.counter("agentrail_x402_reconciled_total", "payments resolved by the reconciler")
        self.reopened = r.counter("agentrail_x402_reopened_total", "settled payments a reorg took back")


class Facilitator:
    def __init__(
        self,
        settings: Settings,
        chain: Chain,
        *,
        rpc: Node,
        store: Store,
        sender: Sender,
        events: Events,
        metrics: Metrics,
    ) -> None:
        self.settings = settings
        self.chain = chain
        self.rpc = rpc
        self.store = store
        self.sender = sender
        self.events = events
        self.metrics = metrics

    # ---------------------------------------------------------------- /supported

    def supported(self) -> SupportedResponse:
        methods = ["eip3009", "permit2"] if self.settings.permit2_enabled else ["eip3009"]
        return SupportedResponse(
            kinds=[
                SupportedKind(
                    x402Version=2,
                    scheme="exact",
                    network=self.settings.network,
                    extra={
                        "assetTransferMethods": methods,
                        "assets": [
                            {"address": a.address, "name": a.name, "version": a.version}
                            for a in self.settings.assets
                        ],
                    },
                )
            ],
            extensions=[],
            signers={"eip155:*": [self.sender.address]},
        )

    # ---------------------------------------------------------------- /verify

    async def verify(self, req: FacilitatorRequest) -> VerifyResponse:
        verdict = await exact.verify(self.settings, self.chain, req)
        self.metrics.verify.inc({"result": "valid" if verdict.valid else (verdict.reason or "invalid")})
        if not verdict.valid or verdict.plan is None:
            return VerifyResponse(is_valid=False, invalid_reason=verdict.reason, payer=verdict.payer)
        return VerifyResponse(
            is_valid=True, payer=verdict.payer, extra={"paymentId": verdict.plan.payment_id}
        )

    # ---------------------------------------------------------------- /settle

    async def settle(self, req: FacilitatorRequest) -> SettleResponse:
        started = time.monotonic()
        try:
            resp = await self._settle(req)
        finally:
            self.metrics.settle_seconds.observe(time.monotonic() - started)
        self.metrics.settle.inc({"result": "success" if resp.success else (resp.error_reason or "failure")})
        return resp

    async def _settle(self, req: FacilitatorRequest) -> SettleResponse:
        ident = exact.identify(self.settings, req)
        known = await self._known(ident)
        if known is not None:
            return known

        verdict = await exact.verify(self.settings, self.chain, req)
        if not verdict.valid or verdict.plan is None:
            # A concurrent duplicate may have claimed AND settled the payment between the lookup above and
            # this verification (which then sees the nonce used): answer with that payment, not a failure.
            known = await self._known(ident)
            return known or self._fail(verdict.reason or errors.UNEXPECTED_SETTLE, verdict.payer)
        plan = verdict.plan

        row, created = await self.store.claim(plan, self.settings.network)
        if not created:
            return await self._duplicate(row, plan.payload_hash)
        log.info("settle_claimed", extra={"payment": row.id, "payer": row.payer, "method": row.method})

        async def record(sent: SentTx) -> None:
            await self.store.mark_submitted(
                row.id, sent.hash, sent.nonce, sent.max_fee_per_gas, sent.max_priority_fee_per_gas
            )

        try:
            sent = await self.sender.send(plan.to, plan.data, record)
        except SendRejectedError as e:
            # Nothing reached the chain. If a competing settlement used the nonce first, report it as such.
            log.warning("settle_rejected", extra={"payment": row.id, "reason": e.reason})
            return self.response(await self._finish_unsent(row, errors.INVALID_TX_STATE))
        except BroadcastUncertainError:
            current = await self.store.get(row.id)
            return self.response(current or row)
        self.metrics.txs.inc({"kind": "initial"})
        log.info("settle_broadcast", extra={"payment": row.id, "tx": sent.hash})
        return self.response(await self._await_receipt(row, sent.hash))

    async def _known(self, ident: exact.Identity | None) -> SettleResponse | None:
        """The answer for a payment already in the store, or None."""
        if ident is None:
            return None
        existing = await self.store.get(ident.payment_id)
        return None if existing is None else await self._duplicate(existing, ident.payload_hash)

    async def _await_receipt(self, row: PaymentRow, tx_hash: str) -> PaymentRow:
        deadline = time.monotonic() + self.settings.receipt_timeout_s
        while time.monotonic() < deadline:
            receipt = await self.rpc.receipt(tx_hash)
            if receipt is not None:
                if receipt.status == 1:
                    done = await self.store.mark_settled(row.id, tx_hash, receipt.block_number)
                else:
                    done = await self._finish_unsent(row, errors.INVALID_TX_STATE)
                if done is not None:
                    await self.events.publish(done)
                return done or await self._reload(row)
            await asyncio.sleep(RECEIPT_POLL_S)
        return await self._reload(row)  # still `submitted`: settlement_pending, the reconciler finishes it

    async def _finish_unsent(self, row: PaymentRow, reason: str) -> PaymentRow:
        """The facilitator's own tx did not settle. If the nonce is used anyway (settled by someone else,
        e.g. the payer front-running with the same authorization), the payment is settled; otherwise it
        failed."""
        if await self.nonce_used(row):
            tx = await self.settled_elsewhere_tx(row)
            done = await self.store.mark_settled(row.id, tx, None)
        else:
            done = await self.store.mark_failed(row.id, reason)
        if done is not None:
            await self.events.publish(done)
            return done
        return await self._reload(row)

    async def _duplicate(self, row: PaymentRow, payload_hash: str) -> SettleResponse:
        self.metrics.duplicates.inc({"status": row.status})
        if row.payload_hash != payload_hash:
            return self._fail(errors.PAYLOAD_CONFLICT, row.payer)
        if not row.terminal:
            waited = await self.events.wait(
                row.id, lambda: self.store.get(row.id), self.settings.receipt_timeout_s
            )
            row = waited or row
        return self.response(row)

    async def _reload(self, row: PaymentRow) -> PaymentRow:
        return await self.store.get(row.id) or row

    # ---------------------------------------------------------------- shared with the reconciler

    async def nonce_used(self, row: PaymentRow) -> bool:
        if row.method == "permit2":
            return await self.chain.permit2_nonce_used(row.payer, int(row.nonce))
        return await self.chain.authorization_state(row.asset, row.payer, hex_to_bytes(row.nonce))

    async def settled_elsewhere_tx(self, row: PaymentRow) -> str | None:
        if row.method != "eip3009":
            return None
        head = await self.rpc.block_number()
        return await self.chain.authorization_used_tx(
            row.asset, row.payer, hex_to_bytes(row.nonce), head - 10_000
        )

    def response(self, row: PaymentRow) -> SettleResponse:
        net = self.settings.network
        if row.status == "settled":
            return SettleResponse(
                success=True,
                payer=row.payer,
                transaction=row.tx_hash or "",
                network=net,
                amount=str(row.amount),
            )
        if row.status == "failed":
            return SettleResponse(
                success=False,
                error_reason=row.error_reason,
                payer=row.payer,
                transaction=row.tx_hash or "",
                network=net,
            )
        if row.tx_hash:
            return SettleResponse(
                success=False,
                error_reason=errors.SETTLEMENT_PENDING,
                payer=row.payer,
                transaction=row.tx_hash,
                network=net,
            )
        return SettleResponse(
            success=False, error_reason=errors.UNEXPECTED_SETTLE, payer=row.payer, transaction="", network=net
        )

    def _fail(self, reason: str, payer: str | None) -> SettleResponse:
        return SettleResponse(
            success=False, error_reason=reason, payer=payer, transaction="", network=self.settings.network
        )
