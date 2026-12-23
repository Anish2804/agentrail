"""Settlement store (Postgres): one row per payment, keyed by its on-chain replay identity (`payment_id`).

State machine (every transition is a conditional UPDATE, so concurrent writers cannot skip or reverse a
state):

    settling --(tx signed, before broadcast)--> submitted --(receipt / AuthorizationUsed log)--> settled
        |                                           |  (fee-bump replacement keeps `submitted`, same tx nonce)
        +--(expired, rejected by node)--> failed <--+--(reverted, expired unused)

    settled --(a reorg dropped the transaction)--> submitted (`reopen`, ADR-056)

`claim` is INSERT ... ON CONFLICT DO NOTHING: across any number of processes exactly one request owns a
payment.
Schema: infra/migrations (Alembic), mirrored by `payments` below.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Literal

from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    Integer,
    MetaData,
    Numeric,
    Table,
    Text,
    func,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from agentrail_facilitator.schemes.exact import SettlementPlan

Status = Literal["settling", "submitted", "settled", "failed"]
TERMINAL: Final = frozenset({"settled", "failed"})

metadata = MetaData()
payments = Table(
    "x402_payments",
    metadata,
    Column("id", Text, primary_key=True),
    Column("payload_hash", Text, nullable=False),
    Column("network", Text, nullable=False),
    Column("method", Text, nullable=False),
    Column("asset", Text, nullable=False),
    Column("payer", Text, nullable=False),
    Column("pay_to", Text, nullable=False),
    Column("amount", Numeric(78, 0), nullable=False),
    Column("nonce", Text, nullable=False),
    Column("valid_before", BigInteger, nullable=False),
    Column("status", Text, nullable=False),
    Column("tx_to", Text, nullable=False),
    Column("calldata", Text, nullable=False),
    Column("tx_hash", Text),
    Column("tx_hashes", JSONB, nullable=False, server_default="[]"),
    Column("tx_nonce", BigInteger),
    Column("max_fee_per_gas", Numeric(78, 0)),
    Column("max_priority_fee_per_gas", Numeric(78, 0)),
    Column("attempts", Integer, nullable=False, server_default="0"),
    Column("error_reason", Text),
    Column("block_number", BigInteger),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)


@dataclass(frozen=True)
class PaymentRow:
    id: str
    payload_hash: str
    network: str
    method: str
    asset: str
    payer: str
    pay_to: str
    amount: int
    nonce: str
    valid_before: int
    status: Status
    tx_to: str
    calldata: str
    tx_hash: str | None
    tx_hashes: tuple[str, ...]
    tx_nonce: int | None
    max_fee_per_gas: int | None
    max_priority_fee_per_gas: int | None
    attempts: int
    error_reason: str | None
    block_number: int | None
    created_at: datetime
    updated_at: datetime

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL

    def public(self) -> dict[str, Any]:
        """What GET /payments/{id} shows (no calldata: it embeds the payer's signature)."""
        return {
            "id": self.id,
            "status": self.status,
            "network": self.network,
            "method": self.method,
            "asset": self.asset,
            "payer": self.payer,
            "payTo": self.pay_to,
            "amount": str(self.amount),
            "transaction": self.tx_hash,
            "blockNumber": self.block_number,
            "errorReason": self.error_reason,
            "attempts": self.attempts,
            "createdAt": self.created_at.isoformat(),
            "updatedAt": self.updated_at.isoformat(),
        }


def _row(m: Any) -> PaymentRow:
    def opt_int(v: Any) -> int | None:
        return None if v is None else int(v)

    return PaymentRow(
        id=m["id"],
        payload_hash=m["payload_hash"],
        network=m["network"],
        method=m["method"],
        asset=m["asset"],
        payer=m["payer"],
        pay_to=m["pay_to"],
        amount=int(m["amount"]),
        nonce=m["nonce"],
        valid_before=int(m["valid_before"]),
        status=m["status"],
        tx_to=m["tx_to"],
        calldata=m["calldata"],
        tx_hash=m["tx_hash"],
        tx_hashes=tuple(m["tx_hashes"] or ()),
        tx_nonce=opt_int(m["tx_nonce"]),
        max_fee_per_gas=opt_int(m["max_fee_per_gas"]),
        max_priority_fee_per_gas=opt_int(m["max_priority_fee_per_gas"]),
        attempts=int(m["attempts"]),
        error_reason=m["error_reason"],
        block_number=opt_int(m["block_number"]),
        created_at=m["created_at"],
        updated_at=m["updated_at"],
    )


class Store:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def get(self, payment_id: str) -> PaymentRow | None:
        async with self._engine.connect() as c:
            m = (await c.execute(select(payments).where(payments.c.id == payment_id))).mappings().first()
        return None if m is None else _row(m)

    async def claim(self, plan: SettlementPlan, network: str) -> tuple[PaymentRow, bool]:
        """Insert the payment in `settling` if absent. Returns (row, created): created is True for exactly
        one caller."""
        stmt = (
            pg_insert(payments)
            .values(
                id=plan.payment_id,
                payload_hash=plan.payload_hash,
                network=network,
                method=plan.method,
                asset=plan.asset,
                payer=plan.payer,
                pay_to=plan.pay_to,
                amount=plan.amount,
                nonce=plan.nonce,
                valid_before=plan.valid_before,
                status="settling",
                tx_to=plan.to,
                calldata="0x" + plan.data.hex(),
            )
            .on_conflict_do_nothing(index_elements=[payments.c.id])
            .returning(payments)
        )
        async with self._engine.begin() as c:
            m = (await c.execute(stmt)).mappings().first()
        if m is not None:
            return _row(m), True
        row = await self.get(plan.payment_id)
        if row is None:  # pragma: no cover  (rows are never deleted)
            raise RuntimeError("claimed payment vanished")
        return row, False

    async def _transition(self, payment_id: str, from_: Sequence[Status], **values: Any) -> PaymentRow | None:
        stmt = (
            update(payments)
            .where(payments.c.id == payment_id, payments.c.status.in_(list(from_)))
            .values(updated_at=func.now(), **values)
            .returning(payments)
        )
        async with self._engine.begin() as c:
            m = (await c.execute(stmt)).mappings().first()
        return None if m is None else _row(m)

    async def mark_submitted(
        self, payment_id: str, tx_hash: str, tx_nonce: int, max_fee: int, priority_fee: int
    ) -> PaymentRow | None:
        """settling -> submitted (first broadcast) or submitted -> submitted (replacement); appends to
        tx_hashes."""
        return await self._transition(
            payment_id,
            ("settling", "submitted"),
            status="submitted",
            tx_hash=tx_hash,
            tx_hashes=payments.c.tx_hashes.op("||")(func.jsonb_build_array(tx_hash)),
            tx_nonce=tx_nonce,
            max_fee_per_gas=max_fee,
            max_priority_fee_per_gas=priority_fee,
            attempts=payments.c.attempts + 1,
        )

    async def mark_settled(
        self, payment_id: str, tx_hash: str | None, block_number: int | None
    ) -> PaymentRow | None:
        return await self._transition(
            payment_id,
            ("settling", "submitted"),
            status="settled",
            tx_hash=tx_hash,
            block_number=block_number,
        )

    async def mark_failed(self, payment_id: str, reason: str) -> PaymentRow | None:
        return await self._transition(
            payment_id, ("settling", "submitted"), status="failed", error_reason=reason
        )

    async def reopen(self, payment_id: str) -> PaymentRow | None:
        """settled -> submitted: a reorg took the settlement back. Its attempts count from zero again."""
        return await self._transition(
            payment_id, ("settled",), status="submitted", block_number=None, attempts=0
        )

    async def settled_within(self, network: str, seconds: float) -> list[PaymentRow]:
        stmt = (
            select(payments)
            .where(
                payments.c.network == network,
                payments.c.status == "settled",
                payments.c.updated_at >= func.now() - func.make_interval(0, 0, 0, 0, 0, 0, seconds),
            )
            .order_by(payments.c.updated_at)
        )
        async with self._engine.connect() as c:
            return [_row(m) for m in (await c.execute(stmt)).mappings()]

    async def unfinished(self, network: str, older_than_s: float, limit: int = 50) -> list[PaymentRow]:
        """Unfinished rows of ONE network: facilitators of different chains may share the database."""
        stmt = (
            select(payments)
            .where(
                payments.c.network == network,
                payments.c.status.in_(["settling", "submitted"]),
                payments.c.updated_at < func.now() - func.make_interval(0, 0, 0, 0, 0, 0, older_than_s),
            )
            .order_by(payments.c.updated_at)
            .limit(limit)
        )
        async with self._engine.connect() as c:
            return [_row(m) for m in (await c.execute(stmt)).mappings()]

    async def recent(self, network: str, limit: int) -> list[PaymentRow]:
        """Newest payments of one network, by creation."""
        stmt = (
            select(payments)
            .where(payments.c.network == network)
            .order_by(payments.c.created_at.desc(), payments.c.id)
            .limit(limit)
        )
        async with self._engine.connect() as c:
            return [_row(m) for m in (await c.execute(stmt)).mappings()]

    async def counts(self, network: str | None = None) -> dict[str, int]:
        stmt = select(payments.c.status, func.count()).group_by(payments.c.status)
        if network is not None:
            stmt = stmt.where(payments.c.network == network)
        async with self._engine.connect() as c:
            res = await c.execute(stmt)
            return {str(s): int(n) for s, n in res}
