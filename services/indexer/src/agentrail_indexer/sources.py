"""Which contracts are indexed, and the log queries that cover them."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agentrail_indexer.abi import EVENTS_FILE, topic
from agentrail_indexer.abi import load_events as _events
from agentrail_indexer.chain import LogQuery
from agentrail_shared.evm import checksum, keccak, to_hex

ACCOUNT: Final = "AgentAccount"
"""Accounts are found on-chain (AccountCreated), not configured."""
STATIC: Final = {
    "factory": "AgentAccountFactory",
    "passkey_validator": "PasskeyValidator",
    "session_validator": "SessionKeyValidator",
    "spend_guard": "SpendGuardHook",
    "paymaster": "AgentPaymaster",
    "marketplace": "ComputeMarketplace",
}
ACCOUNTS_PER_QUERY: Final = 200


def _pad(address: str) -> str:
    return "0x" + "00" * 12 + address[2:].lower()


class Sources(BaseModel):
    """All events of the static contracts; token transfers and UserOperations only of known accounts."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    start_block: int = Field(ge=0)
    factory: tuple[str, ...]
    passkey_validator: tuple[str, ...] = ()
    session_validator: tuple[str, ...] = ()
    spend_guard: tuple[str, ...] = ()
    paymaster: tuple[str, ...] = ()
    marketplace: tuple[str, ...] = ()
    token: tuple[str, ...] = ()
    entry_point: tuple[str, ...] = ()

    @field_validator("*", mode="after")
    @classmethod
    def _addresses(cls, v: Any) -> Any:
        return tuple(sorted({checksum(a) for a in v})) if isinstance(v, tuple) else v

    @classmethod
    def from_deployment(cls, dep: Mapping[str, Any], marketplaces: Iterable[str] = ()) -> Sources:
        """From packages/contracts/deployments/<chainId>.json (84532 has two session validators, ADR-036)."""
        sessions = [dep[k] for k in ("sessionValidator", "sessionValidatorX402") if k in dep]
        return cls(
            start_block=dep["deployedAtBlock"],
            factory=(dep["factory"],),
            passkey_validator=(dep["passkeyValidator"],),
            session_validator=tuple(sessions),
            spend_guard=(dep["spendGuardHook"],),
            paymaster=(dep["paymaster"],),
            marketplace=tuple(marketplaces),
            token=(dep["token"],),
            entry_point=(dep["entryPoint"],),
        )

    def kinds(self) -> dict[str, str]:
        """address -> contract kind."""
        out = {a: kind for f, kind in STATIC.items() for a in getattr(self, f)}
        return out | dict.fromkeys(self.token, "Token") | dict.fromkeys(self.entry_point, "EntryPoint")

    def fingerprint(self) -> str:
        """Changes when the sources or the event ABIs change: the index is then rebuilt from start_block."""
        body = json.dumps(self.model_dump(), sort_keys=True).encode() + EVENTS_FILE.read_bytes()
        return to_hex(keccak(body))

    def static_queries(self) -> list[LogQuery]:
        by_kind = {kind: getattr(self, f) for f, kind in STATIC.items() if getattr(self, f)}
        addresses = tuple(a for group in by_kind.values() for a in group)
        topics = tuple(sorted({t for kind in by_kind for t in _events()[kind]}))
        return [LogQuery(addresses, (topics,))] if addresses else []

    def account_queries(self, accounts: Iterable[str]) -> list[LogQuery]:
        known = sorted(accounts)
        out: list[LogQuery] = []
        for i in range(0, len(known), ACCOUNTS_PER_QUERY):
            group = tuple(known[i : i + ACCOUNTS_PER_QUERY])
            padded = tuple(_pad(a) for a in group)
            out.append(LogQuery(group, (tuple(sorted(_events()[ACCOUNT])),)))
            if self.token:
                transfer = (topic("Token", "Transfer"),)
                out.append(LogQuery(self.token, (transfer, padded)))
                out.append(LogQuery(self.token, (transfer, None, padded)))
            if self.entry_point:
                out.append(LogQuery(self.entry_point, (tuple(sorted(_events()["EntryPoint"])), None, padded)))
        return out
