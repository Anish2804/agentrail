"""Settings (env prefix INDEXER_). Testnet only: chain 31337 or 84532. No keys: the indexer only reads."""

from __future__ import annotations

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from agentrail_indexer.sources import Sources


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="INDEXER_", extra="ignore")

    rpc_url: str
    chain_id: int
    database_url: str
    sources: Sources = Field(description="JSON; `agentrail-indexer sources` writes it from a deployment file")
    range_size: int = Field(
        default=200, ge=1, le=10_000, description="blocks per eth_getLogs while catching up"
    )
    tip_window: int = Field(default=64, ge=1, le=1024, description="blocks below the head read one by one")
    interval_s: float = Field(default=0.5, gt=0)
    max_streams: int = Field(default=100, ge=1)
    host: str = "127.0.0.1"
    port: int = Field(default=18050, ge=1, le=65535)

    @field_validator("chain_id")
    @classmethod
    def _testnet_only(cls, v: int) -> int:
        if v not in (31337, 84532):
            raise ValueError("chain id must be 31337 (Anvil) or 84532 (Base Sepolia)")
        return v
