"""The agent's mandate: the local policy every payment must pass before the session key signs (ADR-039).

Defense in depth (ARCHITECTURE.md): this check runs first, in the agent process; the facilitator and
resource server check their own rules; the SessionKeyValidator on-chain is the real boundary (ADR-036 caps
every ERC-1271 payment). A mandate may only be *stricter* than the on-chain session:
`main.check_against_chain` refuses to start an agent whose per-payment limit exceeds the session's
`x402PerPaymentCap`.

The LLM never supplies anything evaluated here except the URL it wants: the amount, payee, asset and network
come from the resource server's 402 challenge, and the mandate is fixed configuration the LLM cannot change.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agentrail_agent.risk import RiskLimits
from agentrail_shared.evm import checksum

SUPPORTED_SCHEME: Final = "exact"
SUPPORTED_METHOD: Final = "eip3009"  # smart accounts pay through ERC-1271 + ERC-3009 (ADR-037)


class Mandate(BaseModel):
    """What one agent may pay for. Amounts are integer base units of `asset` (USDC: 6 decimals)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    chain_id: int = Field(gt=0)
    account: str
    signer: str
    validator: str
    asset: str
    max_per_payment: int = Field(gt=0)
    daily_limit: int = Field(gt=0)
    max_payments_per_day: int = Field(gt=0, le=1024)
    approval_above: int | None = Field(default=None, ge=0)
    # who releases a payment above approval_above: an operator (token) or the owner's passkey (ADR-042)
    approval_by: Literal["operator", "owner"] = "operator"
    pay_to: frozenset[str] = Field(min_length=1)
    hosts: frozenset[str] = Field(min_length=1)
    expires_at: int = Field(gt=0)
    risk: RiskLimits = Field(default_factory=RiskLimits)

    @field_validator("account", "signer", "validator", "asset")
    @classmethod
    def _address(cls, v: str) -> str:
        return checksum(v)

    @field_validator("pay_to")
    @classmethod
    def _addresses(cls, v: frozenset[str]) -> frozenset[str]:
        return frozenset(checksum(a) for a in v)

    @field_validator("hosts")
    @classmethod
    def _hosts(cls, v: frozenset[str]) -> frozenset[str]:
        return frozenset(h.lower() for h in v)

    @property
    def network(self) -> str:
        return f"eip155:{self.chain_id}"


@dataclass(frozen=True)
class PaymentIntent:
    """A payment the agent is about to make, built from a 402 challenge (never from LLM text)."""

    url: str
    pay_to: str
    asset: str
    network: str
    amount: int
    scheme: str
    method: str


class Verdict(StrEnum):
    ALLOW = "allow"
    APPROVE = "approve"  # allowed only after a human approves it
    DENY = "deny"


class Reason(StrEnum):
    OK = "ok"
    NEEDS_APPROVAL = "needs_approval"
    MANDATE_EXPIRED = "mandate_expired"
    WRONG_NETWORK = "wrong_network"
    WRONG_ASSET = "wrong_asset"
    UNSUPPORTED_SCHEME = "unsupported_scheme"
    HOST_NOT_ALLOWED = "host_not_allowed"
    PAYEE_NOT_ALLOWED = "payee_not_allowed"
    NON_POSITIVE_AMOUNT = "non_positive_amount"
    OVER_PER_PAYMENT = "over_per_payment_limit"
    OVER_DAILY_COUNT = "over_daily_payment_count"
    OVER_DAILY_LIMIT = "over_daily_limit"
    OVER_TASK_BUDGET = "over_task_budget"
    OVER_PRICE_CAP = "over_requested_price_cap"


@dataclass(frozen=True)
class Decision:
    verdict: Verdict
    reason: Reason


def host_of(url: str) -> str | None:
    """`host[:port]` of an http(s) URL, lower-cased; None otherwise (file:, data:, credentials in URL)."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        return None
    return parts.netloc.lower()


def host_allowed(mandate: Mandate, url: str) -> bool:
    host = host_of(url)
    return host is not None and host in mandate.hosts


def evaluate(
    mandate: Mandate,
    intent: PaymentIntent,
    *,
    now: int,
    spent_24h: int,
    count_24h: int,
    task_remaining: int | None = None,
    price_cap: int | None = None,
) -> Decision:
    """Pure policy check. `spent_24h` / `count_24h` include payments still in flight (reserved)."""
    checks: list[tuple[bool, Reason]] = [
        (now >= mandate.expires_at, Reason.MANDATE_EXPIRED),
        (intent.network != mandate.network, Reason.WRONG_NETWORK),
        (checksum(intent.asset) != mandate.asset, Reason.WRONG_ASSET),
        (
            intent.scheme != SUPPORTED_SCHEME or intent.method != SUPPORTED_METHOD,
            Reason.UNSUPPORTED_SCHEME,
        ),
        (not host_allowed(mandate, intent.url), Reason.HOST_NOT_ALLOWED),
        (checksum(intent.pay_to) not in mandate.pay_to, Reason.PAYEE_NOT_ALLOWED),
        (intent.amount <= 0, Reason.NON_POSITIVE_AMOUNT),
        (intent.amount > mandate.max_per_payment, Reason.OVER_PER_PAYMENT),
        (price_cap is not None and intent.amount > price_cap, Reason.OVER_PRICE_CAP),
        (count_24h + 1 > mandate.max_payments_per_day, Reason.OVER_DAILY_COUNT),
        (spent_24h + intent.amount > mandate.daily_limit, Reason.OVER_DAILY_LIMIT),
        (task_remaining is not None and intent.amount > task_remaining, Reason.OVER_TASK_BUDGET),
    ]
    for failed, reason in checks:
        if failed:
            return Decision(Verdict.DENY, reason)
    if mandate.approval_above is not None and intent.amount > mandate.approval_above:
        return Decision(Verdict.APPROVE, Reason.NEEDS_APPROVAL)
    return Decision(Verdict.ALLOW, Reason.OK)
