"""Facilitator configuration (environment, prefix FACILITATOR_). Testnet and local Anvil only."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Final

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from agentrail_shared.evm import ADDRESS_RE, checksum
from agentrail_shared.x402.addresses import PERMIT2, X402_EXACT_PERMIT2_PROXY

__all__ = ["PERMIT2", "X402_EXACT_PERMIT2_PROXY", "Asset", "Settings"]

ALLOWED_CHAINS: Final = frozenset({31337, 84532})
"""Anvil and Base Sepolia. Never mainnet (CLAUDE.md)."""

BASE_SEPOLIA_USDC: Final = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"


@dataclass(frozen=True)
class Asset:
    """An ERC-3009 token the facilitator settles, with its EIP-712 domain name / version."""

    address: str
    name: str
    version: str


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FACILITATOR_", extra="ignore")

    rpc_url: str
    chain_id: int
    private_key: SecretStr = Field(description="settlement signer (pays gas); never logged")
    database_url: str
    redis_url: str
    host: str = "127.0.0.1"
    port: int = Field(default=18402, ge=1, le=65535)
    assets_json: str = Field(
        default="",
        alias="FACILITATOR_ASSETS",
        description='JSON list [{"address","name","version"}]; default: Circle USDC on Base Sepolia',
    )
    api_keys: str = Field(default="", description="comma-separated bearer keys for /verify and /settle")
    operator_token: SecretStr = Field(
        default=SecretStr(""),
        description="enables GET /payments (the console's payment stream); >= 32 characters",
    )
    permit2_enabled: bool = True
    receipt_timeout_s: float = Field(default=30.0, gt=0, le=600)
    min_validity_s: int = Field(default=6, ge=0, le=600, description="validBefore must be >= now + this")
    clock_skew_s: int = Field(default=30, ge=0, le=600)
    max_gas: int = Field(default=400_000, gt=21_000, le=5_000_000)
    max_fee_per_gas_wei: int = Field(default=50 * 10**9, gt=0)
    requests_per_minute: int = Field(default=600, ge=1)
    reconcile_interval_s: float = Field(default=5.0, gt=0)
    stuck_after_s: float = Field(default=30.0, gt=0)
    reorg_watch_s: float = Field(default=600.0, gt=0, description="recheck payments this young after a reorg")

    @field_validator("chain_id")
    @classmethod
    def _testnet_only(cls, v: int) -> int:
        if v not in ALLOWED_CHAINS:
            raise ValueError(f"chain {v} not allowed (Anvil 31337 / Base Sepolia 84532 only)")
        return v

    @model_validator(mode="after")
    def _key_shape(self) -> Settings:
        k = self.private_key.get_secret_value()
        if len(k) != 66 or not k.startswith("0x"):  # noqa: PLR2004
            raise ValueError("FACILITATOR_PRIVATE_KEY must be a 0x-prefixed 32-byte hex key")
        if 0 < len(self.operator_token.get_secret_value()) < 32:  # noqa: PLR2004
            raise ValueError("FACILITATOR_OPERATOR_TOKEN needs at least 32 characters")
        _ = self.assets  # validate eagerly
        return self

    @property
    def network(self) -> str:
        return f"eip155:{self.chain_id}"

    @property
    def assets(self) -> tuple[Asset, ...]:
        if not self.assets_json:
            if self.chain_id != 84532:  # noqa: PLR2004
                raise ValueError("FACILITATOR_ASSETS is required off Base Sepolia")
            return (Asset(BASE_SEPOLIA_USDC, "USDC", "2"),)
        raw = json.loads(self.assets_json)
        out = []
        for a in raw:
            if not ADDRESS_RE.fullmatch(str(a["address"])):
                raise ValueError(f"bad asset address {a['address']!r}")
            out.append(Asset(checksum(a["address"]), str(a["name"]), str(a["version"])))
        if not out:
            raise ValueError("FACILITATOR_ASSETS is empty")
        return tuple(out)

    @property
    def bearer_keys(self) -> frozenset[str]:
        return frozenset(k.strip() for k in self.api_keys.split(",") if k.strip())

    def asset(self, address: str) -> Asset | None:
        return next((a for a in self.assets if a.address.lower() == address.lower()), None)
