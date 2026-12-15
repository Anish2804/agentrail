"""Risk agent: deterministic checks on the agent's own payment history, after the mandate (ADR-040).

The mandate bounds *how much* an agent may spend; these rules look for spending that is allowed but
unusual, the shape a compromised or prompt-injected agent takes inside its limits:

* velocity: too many payments in the last minute (a loop that pays for the same thing again and again);
* new payee: the first payment to a payee with no settled history is capped lower;
* price jump: a payee suddenly charging far above its own recent median;
* unknown outcomes: payments whose outcome was never observed pile up (stop and reconcile first).

The risk agent is deliberately not an LLM: it reads the payment history, which is derived from third-party
402 challenges, and an LLM judge would be one more thing an attacker could talk to. It can only refuse a
payment the mandate allowed; it never approves anything the mandate refused or sent to a human.
"""

from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum
from statistics import median
from typing import Final

from pydantic import BaseModel, ConfigDict, Field

from agentrail_agent.budget import Entry, Status
from agentrail_shared.evm import checksum

MINUTE_S: Final = 60
MIN_HISTORY_FOR_JUMP: Final = 3


class RiskLimits(BaseModel):
    """Part of the mandate (`risk`). `None` turns a rule off. The defaults apply when `risk` is omitted."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_payments_per_minute: int | None = Field(default=10, gt=0)
    new_payee_max: int | None = Field(default=None, gt=0)
    price_jump_factor: int | None = Field(default=5, ge=2)
    max_unknown: int | None = Field(default=3, gt=0)


class RiskReason(StrEnum):
    VELOCITY = "risk_velocity"
    NEW_PAYEE = "risk_new_payee_amount"
    PRICE_JUMP = "risk_price_jump"
    UNKNOWN_OUTCOMES = "risk_unreconciled_payments"


def assess(
    limits: RiskLimits, *, pay_to: str, amount: int, now: int, history: Iterable[Entry]
) -> RiskReason | None:
    """None if the payment looks normal. `history`: the ledger's entries (the last 24 hours or more)."""
    entries = list(history)
    payee = checksum(pay_to)
    if limits.max_unknown is not None:
        unknown = sum(1 for e in entries if e.status is Status.UNKNOWN)
        if unknown >= limits.max_unknown:
            return RiskReason.UNKNOWN_OUTCOMES
    if limits.max_payments_per_minute is not None:
        recent = sum(1 for e in entries if e.at > now - MINUTE_S)
        if recent + 1 > limits.max_payments_per_minute:
            return RiskReason.VELOCITY
    settled_here = [
        e.amount
        for e in entries
        if e.status is Status.SETTLED and e.pay_to is not None and checksum(e.pay_to) == payee
    ]
    if limits.new_payee_max is not None and not settled_here and amount > limits.new_payee_max:
        return RiskReason.NEW_PAYEE
    if (
        limits.price_jump_factor is not None
        and len(settled_here) >= MIN_HISTORY_FOR_JUMP
        and amount > limits.price_jump_factor * median(settled_here)
    ):
        return RiskReason.PRICE_JUMP
    return None
