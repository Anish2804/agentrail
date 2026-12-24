"""Worker settings (env prefix WORKER_). Testnet only: chain 31337 or 84532."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import SettingsConfigDict

from agentrail_shared.evm import checksum
from agentrail_worker.container import SandboxSettings


def url_list(v: str) -> list[str]:
    parsed = json.loads(v)
    if not isinstance(parsed, list) or not all(
        isinstance(u, str) and u.startswith(("http://", "https://")) for u in parsed
    ):
        raise ValueError("expected a JSON list of http(s) URLs")
    return parsed


class WorkerSettings(SandboxSettings):
    model_config = SettingsConfigDict(env_prefix="WORKER_", extra="ignore")

    rpc_url: str
    chain_id: int
    marketplace: str
    provider: str
    signer_key: SecretStr  # signs quotes and receipts; holds no funds
    relayer_key: SecretStr  # pays gas for submitReceipt / finalize
    redis_url: str
    prices: str = Field(description='JSON {"model name": price in token base units}')
    quote_ttl_s: int = Field(default=120, ge=10, le=3600)
    job_ttl_s: int = Field(default=900, ge=60, le=86_400)
    consumers: int = Field(default=1, ge=1, le=8)
    claim_idle_ms: int = Field(default=30_000, ge=1_000)
    max_deliveries: int = Field(default=3, ge=1, le=10)
    settle_interval_s: float = Field(default=2.0, gt=0)
    verifiers: str = Field(default="[]", description="JSON list of verifier URLs (defence, ADR-048)")
    cheat_mode: Literal["off", "lazy"] = "off"  # a dishonest worker on purpose (agentrail_worker.cheat)
    cheat_rate: float = Field(default=1.0, ge=0, le=1)  # share of jobs cheated on when cheat_mode is on
    model_dir: Path | None = None  # manifest + model files; default: the package's models/ (repo checkout)
    host: str = "127.0.0.1"
    port: int = Field(default=18020, ge=1, le=65535)

    @field_validator("chain_id")
    @classmethod
    def _testnet_only(cls, v: int) -> int:
        if v not in (31337, 84532):
            raise ValueError("WORKER_CHAIN_ID must be 31337 (Anvil) or 84532 (Base Sepolia)")
        return v

    @field_validator("marketplace", "provider")
    @classmethod
    def _address(cls, v: str) -> str:
        return checksum(v)

    @field_validator("prices")
    @classmethod
    def _prices(cls, v: str) -> str:
        parsed = json.loads(v)
        if not isinstance(parsed, dict) or not parsed:
            raise ValueError("WORKER_PRICES: a non-empty JSON object")
        for name, price in parsed.items():
            if not isinstance(name, str) or not isinstance(price, int) or not 0 < price < 1 << 128:
                raise ValueError("WORKER_PRICES: model name -> positive integer price")
        return v

    @field_validator("verifiers")
    @classmethod
    def _verifiers(cls, v: str) -> str:
        url_list(v)
        return v

    def verifier_urls(self) -> list[str]:
        return url_list(self.verifiers)

    def price_table(self) -> dict[str, int]:
        return {str(k): int(p) for k, p in json.loads(self.prices).items()}

    def namespace(self) -> str:
        """Per provider: workers of one provider share its jobs, others on the same Redis do not."""
        return f"agentrail:compute:{self.chain_id}:{self.marketplace.lower()}:{self.provider.lower()}"
