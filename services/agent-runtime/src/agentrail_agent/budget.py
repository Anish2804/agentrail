"""Spend accounting: a rolling 24h ledger for the mandate and per-task budgets (ADR-039).

A payment is *reserved* before it is signed and counts against every limit from that moment, so concurrent
payments cannot together exceed a limit. It is then committed (settled), released (refused before it could
move funds) or left *unknown* (the outcome could not be observed). Unknown payments keep counting: the
ledger errs on the side of having spent the money. The on-chain session limits stay authoritative either
way.

The ledger can persist to a JSON file (atomic replace), so a restarted agent still sees its last 24 hours.
Each signed payment records its payee, ERC-3009 nonce and expiry, so an unknown outcome can later be
reconciled against the token's `authorizationState` (`X402Transport.reconcile`).
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path
from typing import Final

WINDOW_S: Final = 86_400


class Status(StrEnum):
    RESERVED = "reserved"
    SETTLED = "settled"
    UNKNOWN = "unknown"


@dataclass
class Entry:
    id: str
    at: int
    amount: int
    status: Status
    tx: str | None = None
    pay_to: str | None = None
    nonce: str | None = None  # 0x-hex ERC-3009 nonce, once signed
    valid_before: int | None = None  # the authorization cannot settle after this time


class SpendLedger:
    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._entries: dict[str, Entry] = {}
        self.lock = asyncio.Lock()  # held by callers across evaluate + reserve
        if path is not None and path.exists():
            for raw in json.loads(path.read_text()):
                e = Entry(**{**raw, "status": Status(raw["status"])})
                # a reservation from a previous process has an unobserved outcome: count it as spent
                if e.status is Status.RESERVED:
                    e.status = Status.UNKNOWN
                self._entries[e.id] = e

    def window(self, now: int) -> tuple[int, int]:
        """(amount, count) of payments in the last 24h, reserved and unknown included."""
        live = [e for e in self._entries.values() if e.at > now - WINDOW_S]
        return sum(e.amount for e in live), len(live)

    def reserve(self, amount: int, now: int, pay_to: str | None = None) -> str:
        ident = uuid.uuid4().hex
        self._entries[ident] = Entry(ident, now, amount, Status.RESERVED, pay_to=pay_to)
        self._save()
        return ident

    def signed(self, ident: str, nonce: bytes, valid_before: int) -> None:
        """Record what was signed before it is sent: enough to find the payment on-chain later."""
        e = self._entries[ident]
        e.nonce, e.valid_before = "0x" + nonce.hex(), valid_before
        self._save()

    def settle(self, ident: str, tx: str | None) -> None:
        e = self._entries[ident]
        e.status, e.tx = Status.SETTLED, tx
        self._save()

    def mark_unknown(self, ident: str) -> None:
        self._entries[ident].status = Status.UNKNOWN
        self._save()

    def release(self, ident: str) -> None:
        self._entries.pop(ident, None)
        self._save()

    def entries(self) -> list[Entry]:
        return list(self._entries.values())

    def _save(self) -> None:
        if self._path is None:
            return
        tmp = self._path.with_suffix(".tmp")
        data = [{**asdict(e), "status": e.status.value} for e in self._entries.values()]
        tmp.write_text(json.dumps(data))
        os.replace(tmp, self._path)


class TaskBudget:
    """Spend cap for one task (the budget planner gives each task its share). Not persisted: one run."""

    def __init__(self, limit: int) -> None:
        if limit < 0:
            raise ValueError("task budget must be >= 0")
        self.limit = limit
        self._held: dict[str, int] = {}
        self._spent = 0

    @property
    def remaining(self) -> int:
        return self.limit - self._spent - sum(self._held.values())

    @property
    def spent(self) -> int:
        return self._spent

    def hold(self, ident: str, amount: int) -> None:
        if amount > self.remaining:
            raise ValueError("over task budget")
        self._held[ident] = amount

    def spend(self, ident: str) -> None:
        self._spent += self._held.pop(ident, 0)

    def drop(self, ident: str) -> None:
        self._held.pop(ident, None)


def plan_task_budget(
    *, daily_limit: int, spent_24h: int, requested: int | None, share_bps: int = 2_500
) -> int:
    """Budget planner: a task gets what it asked for, capped by a share of what is left of today's limit.

    The default share (25%) keeps one runaway task from using up the whole day.
    """
    left = max(daily_limit - spent_24h, 0)
    cap = left * share_bps // 10_000
    return cap if requested is None else min(requested, cap)
