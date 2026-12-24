"""Settings: env prefix VERIFIER_ or CHALLENGER_. Testnet only: chain 31337 or 84532."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import SettingsConfigDict

from agentrail_shared.evm import checksum
from agentrail_worker.container import SandboxSettings
from agentrail_worker.settings import url_list


class _Common(SandboxSettings):
    rpc_url: str
    chain_id: int
    marketplace: str
    model_dir: Path | None = None
    host: str = "127.0.0.1"

    @field_validator("chain_id")
    @classmethod
    def _testnet_only(cls, v: int) -> int:
        if v not in (31337, 84532):
            raise ValueError("chain id must be 31337 (Anvil) or 84532 (Base Sepolia)")
        return v

    @field_validator("marketplace")
    @classmethod
    def _address(cls, v: str) -> str:
        return checksum(v)


class VerifierSettings(_Common):
    model_config = SettingsConfigDict(env_prefix="VERIFIER_", extra="ignore")

    key: SecretStr  # signs attestations; holds no funds and sends no transactions
    port: int = Field(default=18030, ge=1, le=65535)


class ChallengerSettings(_Common):
    model_config = SettingsConfigDict(env_prefix="CHALLENGER_", extra="ignore")

    key: SecretStr  # posts bonds and pays gas: fund it with only what it may lose
    redis_url: str
    verifiers: str = Field(description="JSON list of verifier URLs")
    sample_rate: float = Field(default=1.0, ge=0, le=1)
    max_bond: int = Field(gt=0, description="token base units per challenge")
    interval_s: float = Field(default=2.0, gt=0)
    port: int = Field(default=18040, ge=1, le=65535)

    @field_validator("verifiers")
    @classmethod
    def _verifiers(cls, v: str) -> str:
        if not url_list(v):
            raise ValueError("CHALLENGER_VERIFIERS: at least one URL")
        return v

    def verifier_urls(self) -> list[str]:
        return url_list(self.verifiers)

    def namespace(self) -> str:
        return f"agentrail:challenger:{self.chain_id}:{self.marketplace.lower()}"
