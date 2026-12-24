"""The indexing loop: follow the chain, and undo what a reorg removed.

Two ways to read a block's logs:
* near the head (`tip_window`), block by block with `eth_getLogs{blockHash}`: the answer belongs to exactly
  that block, whatever reorg happens meanwhile, and its parent must be the last indexed block;
* further back, in ranges: every log's block hash must match that block's header, and the range's last header
  must be the same before and after the read.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Final, Literal

from agentrail_indexer.abi import load_events
from agentrail_indexer.chain import Header, Log, LogQuery, Node, NotReadyError
from agentrail_indexer.sources import ACCOUNT, Sources
from agentrail_indexer.store import ConflictError, Created, Event, State, Store
from agentrail_shared.evm import checksum
from agentrail_shared.metrics import Registry

log = logging.getLogger("agentrail.indexer")
_BACKOFF_MAX_S: Final = 30.0
_WALK: Final = 64
_Fetch = Callable[[LogQuery], Awaitable[list[Log]]]
_ResetReason = Literal["reset", "sources"]


class Metrics:
    def __init__(self, registry: Registry) -> None:
        self.registry = registry
        self.blocks = registry.counter("agentrail_indexer_blocks_total", "Blocks indexed")
        self.events = registry.counter("agentrail_indexer_events_total", "Events stored")
        self.rollbacks = registry.counter("agentrail_indexer_rollbacks_total", "Rollbacks by reason")
        self.errors = registry.counter("agentrail_indexer_errors_total", "Failed steps by kind")
        self.lag = registry.gauge("agentrail_indexer_lag_blocks", "Chain head minus last indexed block")


class Indexer:
    def __init__(
        self,
        node: Node,
        store: Store,
        sources: Sources,
        *,
        metrics: Metrics,
        range_size: int = 200,
        tip_window: int = 64,
        anchor: int = 0,
    ) -> None:
        self._node = node
        self._store = store
        self._sources = sources
        self._kinds = sources.kinds()
        self._fingerprint = sources.fingerprint()
        self._range = range_size
        self._window = tip_window
        self._anchor = anchor
        """The block whose hash tells this chain from another one with the same id (a restarted Anvil)."""
        self._accounts: dict[str, Created] | None = None
        self.metrics = metrics
        self.changed = asyncio.Event()
        """Set and replaced on every write: streams wait on it."""
        self.last_ok: float | None = None

    # ----------------------------------------------------------------- loop

    async def run(self, stop: asyncio.Event, interval_s: float) -> None:
        delay = interval_s
        while not stop.is_set():
            wait = 0.0
            try:
                if not await self.step():
                    wait = interval_s
                delay = interval_s
                self.last_ok = asyncio.get_running_loop().time()
            except (NotReadyError, ConflictError) as e:
                self.metrics.errors.inc({"kind": type(e).__name__})
                log.info("retry", extra={"why": str(e)})
                self._accounts, wait = None, interval_s
            except Exception:
                self.metrics.errors.inc({"kind": "error"})
                log.exception("step_failed")
                self._accounts = None
                delay = min(delay * 2, _BACKOFF_MAX_S)
                wait = delay
            if wait:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), wait)

    async def step(self) -> bool:
        """One unit of work. True: there may be more to do right away."""
        tip = await self._store.state()
        if tip is None:
            genesis = await self._must(self._anchor)
            await self._store.create(
                genesis=genesis.hash, sources=self._fingerprint, start_block=self._sources.start_block
            )
            return True
        if tip.sources != self._fingerprint:
            await self._reset(tip, "sources")
            return True
        head = await self._node.header(None)
        if head is None:
            raise NotReadyError("node has no latest block")
        self.metrics.lag.set(max(head.number - tip.tip_number, 0))
        if head.number <= tip.tip_number:
            return await self._at_or_behind(tip, head)
        first = tip.tip_number + 1
        if head.number - first >= self._window:
            return await self._index_range(tip, first, head)
        return await self._index_block(tip, first, head)

    async def _must(self, number: int) -> Header:
        h = await self._node.header(number)
        if h is None:
            raise NotReadyError(f"node does not have block {number}")
        return h

    def _wake(self) -> None:
        self.changed.set()
        self.changed = asyncio.Event()

    # ----------------------------------------------------------------- forward

    async def _index_block(self, tip: State, number: int, head: Header) -> bool:
        h = head if number == head.number else await self._must(number)
        if tip.tip_hash and h.parent_hash != tip.tip_hash:
            await self._reorg(tip)
            return True

        async def fetch(q: LogQuery) -> list[Log]:
            return await self._node.logs_at(h.hash, q) if q.may_match(h.bloom) else []

        accounts = await self._known()
        logs, created = await self._collect(fetch, accounts)
        if any(x.block_hash != h.hash for x in logs):
            raise NotReadyError("logs of another block")
        await self._write(tip, [h], logs, {h.number: h}, created, head)
        return number < head.number

    async def _index_range(self, tip: State, first: int, head: Header) -> bool:
        last = min(first + self._range - 1, head.number - self._window)
        if tip.tip_hash and (await self._must(tip.tip_number)).hash != tip.tip_hash:
            await self._reorg(tip)
            return True
        end = await self._must(last)

        async def fetch(q: LogQuery) -> list[Log]:
            return await self._node.logs_in(first, last, q)

        accounts = await self._known()
        logs, created = await self._collect(fetch, accounts)
        numbers = sorted({x.block_number for x in logs} | {last})
        headers = {n: end if n == last else await self._must(n) for n in numbers}
        if any(headers[x.block_number].hash != x.block_hash for x in logs):
            raise NotReadyError("logs and headers disagree")
        if (await self._must(last)).hash != end.hash:
            raise NotReadyError("reorg during a range read")
        await self._write(tip, [headers[n] for n in numbers], logs, headers, created, head, first=first)
        return True

    async def _known(self) -> dict[str, Created]:
        if self._accounts is None:
            self._accounts = await self._store.accounts()
        return self._accounts

    async def _collect(
        self, fetch: _Fetch, accounts: Mapping[str, Created]
    ) -> tuple[list[Log], dict[str, Created]]:
        """Logs of the static contracts, then of the accounts, those created in this read included."""
        found: dict[tuple[int, int], Log] = {}
        for q in self._sources.static_queries():
            found |= {(x.block_number, x.log_index): x for x in await fetch(q)}
        created = dict(accounts)
        for _, x in sorted(found.items()):
            kind = self._kinds.get(checksum(x.address))
            if kind == "AgentAccountFactory" and x.topics[0] in load_events()[kind]:
                who = load_events()[kind][x.topics[0]].decode(x.topics, x.data)["account"]
                created.setdefault(who, Created(x.block_number, x.tx_hash, x.log_index))
        for q in self._sources.account_queries(created):
            found |= {(x.block_number, x.log_index): x for x in await fetch(q)}
        return [found[k] for k in sorted(found)], created

    async def _write(  # noqa: PLR0917
        self,
        tip: State,
        headers: Sequence[Header],
        logs: Sequence[Log],
        by_number: Mapping[int, Header],
        created: dict[str, Created],
        head: Header,
        *,
        first: int | None = None,
    ) -> None:
        events = [
            e for x in logs if (e := self._event(x, by_number[x.block_number].timestamp, created)) is not None
        ]
        await self._store.append(tip, headers, events, head.number)
        self._accounts = created
        self.metrics.blocks.inc(amount=headers[-1].number - (first or headers[-1].number) + 1)
        self.metrics.events.inc(amount=len(events))
        self.metrics.lag.set(head.number - headers[-1].number)
        self._wake()

    def _event(self, x: Log, time: int, created: Mapping[str, Created]) -> Event | None:
        address = checksum(x.address)
        kind = self._kinds.get(address, ACCOUNT)
        abi = load_events()[kind].get(x.topics[0]) if x.topics else None
        if abi is None:  # not an event of this contract
            return None
        args = abi.decode(x.topics, x.data)
        parties = abi.parties(args)
        if kind == ACCOUNT:
            parties = [address, *parties]
        if kind in (ACCOUNT, "Token", "EntryPoint") and not any(
            _since(x, created[p]) for p in parties if p in created
        ):
            return None  # before the account existed: the same answer whether read by block or by range
        job = args.get("jobId")
        return Event(
            x.block_number,
            x.block_hash,
            time,
            x.tx_hash,
            x.log_index,
            address,
            kind,
            abi.name,
            tuple(parties),
            None if job is None else int(job),
            args,
        )

    # ----------------------------------------------------------------- backward

    async def _at_or_behind(self, tip: State, head: Header) -> bool:
        """No new block: the same tip, a reorg to a chain that is not longer, or a lagging node."""
        if head.number == tip.tip_number and head.hash == tip.tip_hash:
            await self._store.seen_head(head.number)
            return False
        if not tip.tip_hash:  # nothing indexed yet and the chain has not reached start_block
            return False
        stored = await self._store.headers_down(head.number, 1)
        if stored and stored[0][0] == head.number:
            if stored[0][1] == head.hash:
                return False  # the node is behind on the same chain
            await self._reorg(tip)
            return True
        if (await self._must(self._anchor)).hash != tip.genesis:
            await self._reset(tip, "reset")
            return True
        return False

    async def _reorg(self, tip: State) -> None:
        """Walk back to the newest stored block that is still canonical and remove everything above it."""
        at = tip.tip_number
        while headers := await self._store.headers_down(at, _WALK):
            for number, stored_hash in headers:
                h = await self._node.header(number)
                if h is not None and h.hash == stored_hash:
                    n = await self._store.rollback(tip, number)
                    self._after_rollback("reorg", tip, number, n)
                    return
            at = headers[-1][0] - 1
        await self._reset(tip, "reset")

    async def _reset(self, tip: State, reason: _ResetReason) -> None:
        genesis = await self._must(self._anchor)
        n = await self._store.reset(
            tip,
            reason,
            genesis=genesis.hash,
            sources=self._fingerprint,
            start_block=self._sources.start_block,
        )
        self._after_rollback(reason, tip, self._sources.start_block - 1, n)

    def _after_rollback(self, reason: str, tip: State, to: int, events: int) -> None:
        self._accounts = None
        self.metrics.rollbacks.inc({"reason": reason})
        log.warning(
            "rollback",
            extra={"reason": reason, "from_block": tip.tip_number, "to_block": to, "events": events},
        )
        self._wake()


def _since(x: Log, c: Created) -> bool:
    return (x.block_number, x.log_index) > (c.block, c.log_index) or x.tx_hash == c.tx_hash
