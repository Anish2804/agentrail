"""Index state in Postgres (schema: infra/migrations 0002).

Writes are one transaction per step, under a lock on the chain's `idx_state` row, and only if the tip is still
the one the caller read: two indexers on one database cannot interleave. `seq` is assigned under that lock, so
per chain it is a gap-tolerant, strictly increasing cursor over events and rollbacks.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Final, Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from agentrail_indexer.chain import Header

Reason = Literal["reorg", "reset", "sources"]
KEEP_HEADERS: Final = 2048


class ConflictError(Exception):
    """Another writer moved the tip."""


@dataclass(frozen=True)
class State:
    genesis: str
    sources: str
    start_block: int
    tip_number: int
    tip_hash: str
    tip_time: int
    head_number: int

    @property
    def lag(self) -> int:
        return max(self.head_number - self.tip_number, 0)


@dataclass(frozen=True)
class Event:
    block_number: int
    block_hash: str
    block_time: int
    tx_hash: str
    log_index: int
    address: str
    contract: str
    name: str
    parties: tuple[str, ...]
    job_id: int | None
    args: dict[str, Any]


@dataclass(frozen=True)
class Created:
    """Where an account was created: logs about it count from that transaction on."""

    block: int
    tx_hash: str
    log_index: int


class Store:
    def __init__(self, engine: AsyncEngine, chain_id: int) -> None:
        self._engine = engine
        self.chain_id = chain_id

    # ----------------------------------------------------------------- writes

    async def state(self) -> State | None:
        async with self._engine.connect() as c:
            return await self._state(c)

    async def _state(self, c: AsyncConnection, *, lock: bool = False) -> State | None:
        sql = (
            "SELECT genesis, sources, start_block, tip_number, tip_hash, tip_time, head_number "
            "FROM idx_state WHERE chain_id = :c"
        )
        row = (
            await c.execute(text(sql + (" FOR UPDATE" if lock else "")), {"c": self.chain_id})
        ).one_or_none()
        return None if row is None else State(*row)

    async def create(self, *, genesis: str, sources: str, start_block: int) -> None:
        async with self._engine.begin() as c:
            await c.execute(
                text(
                    "INSERT INTO idx_state (chain_id, genesis, sources, start_block, tip_number, tip_hash, "
                    "tip_time, head_number) VALUES (:c, :g, :s, :b, :t, '', 0, :t) "
                    "ON CONFLICT (chain_id) DO NOTHING"
                ),
                {"c": self.chain_id, "g": genesis, "s": sources, "b": start_block, "t": start_block - 1},
            )

    async def _locked(self, c: AsyncConnection, tip: State) -> None:
        now = await self._state(c, lock=True)
        if now is None or (now.tip_number, now.tip_hash, now.sources, now.genesis) != (
            tip.tip_number,
            tip.tip_hash,
            tip.sources,
            tip.genesis,
        ):
            raise ConflictError("another indexer moved the tip")

    async def append(self, tip: State, headers: Sequence[Header], events: Sequence[Event], head: int) -> None:
        """Extend the index to `headers[-1]`. `events` in chain order."""
        new = headers[-1]
        async with self._engine.begin() as c:
            await self._locked(c, tip)
            await c.execute(
                text(
                    "INSERT INTO idx_blocks (chain_id, number, hash, parent_hash, timestamp) "
                    "VALUES (:c, :n, :h, :p, :t)"
                ),
                [
                    {"c": self.chain_id, "n": h.number, "h": h.hash, "p": h.parent_hash, "t": h.timestamp}
                    for h in headers
                ],
            )
            for e in events:  # one by one: `seq` must follow chain order
                await c.execute(
                    text(
                        "INSERT INTO idx_events (chain_id, block_number, block_hash, block_time, tx_hash, "
                        "log_index, address, contract, name, parties, job_id, args) "
                        "VALUES (:c, :n, :h, :t, :x, :i, :a, :k, :e, :p, :j, CAST(:g AS jsonb))"
                    ),
                    {
                        "c": self.chain_id,
                        "n": e.block_number,
                        "h": e.block_hash,
                        "t": e.block_time,
                        "x": e.tx_hash,
                        "i": e.log_index,
                        "a": e.address,
                        "k": e.contract,
                        "e": e.name,
                        "p": list(e.parties),
                        "j": e.job_id,
                        "g": json.dumps(e.args),
                    },
                )
            await c.execute(
                text("DELETE FROM idx_blocks WHERE chain_id = :c AND number < :n"),
                {"c": self.chain_id, "n": new.number - KEEP_HEADERS},
            )
            await c.execute(
                text(
                    "UPDATE idx_state SET tip_number = :n, tip_hash = :h, tip_time = :t, head_number = :d, "
                    "updated_at = now() WHERE chain_id = :c"
                ),
                {"c": self.chain_id, "n": new.number, "h": new.hash, "t": new.timestamp, "d": head},
            )

    async def seen_head(self, head: int) -> None:
        async with self._engine.begin() as c:
            await c.execute(
                text("UPDATE idx_state SET head_number = :d, updated_at = now() WHERE chain_id = :c"),
                {"c": self.chain_id, "d": head},
            )

    async def rollback(self, tip: State, to_block: int) -> int:
        """Remove everything above `to_block`, whose stored header becomes the tip. Returns the count."""
        async with self._engine.begin() as c:
            await self._locked(c, tip)
            row = (
                await c.execute(
                    text("SELECT hash, timestamp FROM idx_blocks WHERE chain_id = :c AND number = :n"),
                    {"c": self.chain_id, "n": to_block},
                )
            ).one()
            n = await self._remove_above(c, tip, to_block, "reorg")
            await c.execute(
                text(
                    "UPDATE idx_state SET tip_number = :n, tip_hash = :h, tip_time = :t, updated_at = now() "
                    "WHERE chain_id = :c"
                ),
                {"c": self.chain_id, "n": to_block, "h": row.hash, "t": row.timestamp},
            )
            return n

    async def reset(self, tip: State, reason: Reason, *, genesis: str, sources: str, start_block: int) -> int:
        """Start over: another chain, a reorg deeper than the kept headers, or new sources."""
        async with self._engine.begin() as c:
            await self._locked(c, tip)
            n = await self._remove_above(c, tip, -1, reason)
            await c.execute(
                text(
                    "UPDATE idx_state SET genesis = :g, sources = :s, start_block = :b, tip_number = :t, "
                    "tip_hash = '', tip_time = 0, updated_at = now() WHERE chain_id = :c"
                ),
                {"c": self.chain_id, "g": genesis, "s": sources, "b": start_block, "t": start_block - 1},
            )
            return n

    async def _remove_above(self, c: AsyncConnection, tip: State, to_block: int, reason: Reason) -> int:
        at = {"c": self.chain_id, "n": to_block}
        gone = await c.execute(text("DELETE FROM idx_events WHERE chain_id = :c AND block_number > :n"), at)
        await c.execute(text("DELETE FROM idx_blocks WHERE chain_id = :c AND number > :n"), at)
        await c.execute(
            text(
                "INSERT INTO idx_rollbacks (chain_id, to_block, from_block, events, reason) "
                "VALUES (:c, :n, :f, :e, :r)"
            ),
            {**at, "f": tip.tip_number, "e": gone.rowcount, "r": reason},
        )
        return gone.rowcount

    # ----------------------------------------------------------------- reads for the indexer

    async def headers_down(self, from_number: int, limit: int) -> list[tuple[int, str]]:
        async with self._engine.connect() as c:
            rows = await c.execute(
                text(
                    "SELECT number, hash FROM idx_blocks WHERE chain_id = :c AND number <= :n "
                    "ORDER BY number DESC LIMIT :l"
                ),
                {"c": self.chain_id, "n": from_number, "l": limit},
            )
            return [(r.number, r.hash) for r in rows]

    async def accounts(self) -> dict[str, Created]:
        async with self._engine.connect() as c:
            rows = await c.execute(
                text(
                    "SELECT args->>'account' AS a, block_number, tx_hash, log_index FROM idx_events "
                    "WHERE chain_id = :c AND contract = 'AgentAccountFactory' AND name = 'AccountCreated' "
                    "ORDER BY seq DESC"  # the first creation wins in the dict below
                ),
                {"c": self.chain_id},
            )
            return {r.a: Created(r.block_number, r.tx_hash, r.log_index) for r in rows}

    # ----------------------------------------------------------------- reads for the API

    @asynccontextmanager
    async def snapshot(self) -> AsyncIterator[Snapshot]:
        """All reads of one request see one state of the index, and say which block that is."""
        async with self._engine.connect() as c:
            await c.execution_options(isolation_level="REPEATABLE READ", postgresql_readonly=True)
            state = await self._state(c)
            if state is None:
                raise NotIndexedError("nothing indexed yet")
            yield Snapshot(c, self.chain_id, state)


class NotIndexedError(Exception):
    pass


Row = dict[str, Any]

_EVENT_COLUMNS: Final = (
    "seq, block_number, block_hash, block_time, tx_hash, log_index, address, contract, name, parties, args"
)
_FEED = """
SELECT * FROM (
    (SELECT seq, 'event' AS kind, to_jsonb(e) AS body FROM idx_events e
     WHERE chain_id = :c AND seq > :after
       AND (CAST(:party AS text) IS NULL OR parties @> ARRAY[CAST(:party AS text)])
       AND (CAST(:contract AS text) IS NULL OR contract = :contract)
     ORDER BY seq LIMIT :l)
    UNION ALL
    (SELECT seq, 'rollback', to_jsonb(r) FROM idx_rollbacks r WHERE chain_id = :c AND seq > :after
     ORDER BY seq LIMIT :l)
) f ORDER BY seq LIMIT :l
"""


class Snapshot:
    def __init__(self, conn: AsyncConnection, chain_id: int, state: State) -> None:
        self._c = conn
        self._chain = chain_id
        self.state = state

    async def _all(self, sql: str, **params: Any) -> list[Row]:
        rows = await self._c.execute(text(sql), {"c": self._chain, **params})
        return [dict(r) for r in rows.mappings()]

    async def _one(self, sql: str, **params: Any) -> Row | None:
        rows = await self._all(sql, **params)
        return rows[0] if rows else None

    async def cursor(self) -> int:
        """The newest `seq` of this chain: a stream opened after it misses nothing."""
        row = await self._one(
            "SELECT GREATEST((SELECT max(seq) FROM idx_events WHERE chain_id = :c), "
            "(SELECT max(seq) FROM idx_rollbacks WHERE chain_id = :c), 0) AS seq"
        )
        return int(row["seq"]) if row else 0

    async def feed(self, after: int, limit: int, *, party: str | None, contract: str | None) -> list[Row]:
        """Events and rollbacks after `after`, oldest first. Rollbacks are never filtered out."""
        return await self._all(_FEED, after=after, l=limit, party=party, contract=contract)

    async def events(
        self,
        *,
        limit: int,
        before: int | None = None,
        party: str | None = None,
        contract: str | None = None,
        name: str | None = None,
    ) -> list[Row]:
        return await self._all(
            f"SELECT {_EVENT_COLUMNS} FROM idx_events WHERE chain_id = :c "  # noqa: S608
            "AND (CAST(:before AS bigint) IS NULL OR seq < :before) "
            "AND (CAST(:party AS text) IS NULL OR parties @> ARRAY[CAST(:party AS text)]) "
            "AND (CAST(:contract AS text) IS NULL OR contract = :contract) "
            "AND (CAST(:name AS text) IS NULL OR name = :name) ORDER BY seq DESC LIMIT :l",
            before=before,
            party=party,
            contract=contract,
            name=name,
            l=limit,
        )

    async def accounts(self, *, limit: int, before: int | None) -> list[Row]:
        return await self._all(
            "SELECT * FROM idx_accounts WHERE chain_id = :c AND (CAST(:before AS bigint) IS NULL OR "
            "seq < :before) ORDER BY seq DESC LIMIT :l",
            l=limit,
            before=before,
        )

    async def account(self, account: str) -> Row | None:
        return await self._one("SELECT * FROM idx_accounts WHERE chain_id = :c AND account = :a", a=account)

    async def sessions(self, account: str) -> list[Row]:
        return await self._all(
            "SELECT * FROM idx_sessions WHERE chain_id = :c AND account = :a ORDER BY seq DESC", a=account
        )

    async def caps(self, account: str) -> list[Row]:
        return await self._all(
            "SELECT * FROM idx_caps WHERE chain_id = :c AND account = :a AND cap <> '0' ORDER BY seq",
            a=account,
        )

    async def jobs(
        self,
        *,
        limit: int,
        before: int | None = None,
        marketplace: str | None = None,
        buyer: str | None = None,
        provider: str | None = None,
        status: str | None = None,
    ) -> list[Row]:
        return await self._all(
            "SELECT * FROM idx_jobs WHERE chain_id = :c "
            "AND (CAST(:before AS bigint) IS NULL OR seq < :before) "
            "AND (CAST(:m AS text) IS NULL OR marketplace = :m) "
            "AND (CAST(:b AS text) IS NULL OR buyer = :b) "
            "AND (CAST(:p AS text) IS NULL OR provider = :p) "
            "AND (CAST(:s AS text) IS NULL OR status = :s) ORDER BY seq DESC LIMIT :l",
            before=before,
            m=marketplace,
            b=buyer,
            p=provider,
            s=status,
            l=limit,
        )

    async def job(self, marketplace: str, job_id: int) -> Row | None:
        return await self._one(
            "SELECT * FROM idx_jobs WHERE chain_id = :c AND marketplace = :m AND job_id = :j",
            m=marketplace,
            j=job_id,
        )

    async def job_events(self, marketplace: str, job_id: int) -> list[Row]:
        return await self._all(
            f"SELECT {_EVENT_COLUMNS} FROM idx_events WHERE chain_id = :c AND address = :m "  # noqa: S608
            "AND job_id = :j ORDER BY seq",
            m=marketplace,
            j=job_id,
        )

    async def providers(self, *, limit: int) -> list[Row]:
        return await self._all(
            "SELECT * FROM idx_providers WHERE chain_id = :c ORDER BY seq DESC LIMIT :l", l=limit
        )

    async def last_rollback(self) -> Row | None:
        return await self._one("SELECT * FROM idx_rollbacks WHERE chain_id = :c ORDER BY seq DESC LIMIT 1")
