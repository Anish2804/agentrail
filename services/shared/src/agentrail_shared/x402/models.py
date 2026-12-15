"""x402 v2 wire types (coinbase/x402 @ 0e6e8c55, specs/x402-specification-v2.md section 5 and 7; ADR-007).

JSON names are camelCase (aliases); Python attributes are snake_case. Amounts and timestamps are
decimal strings on the wire and ints in code (`amount_int`), never floats. Unknown fields are kept
(`extra="allow"`) so objects round-trip, but only the fields named here are ever trusted.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Final, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from agentrail_shared.evm import ADDRESS_RE, BYTES32_RE, HEX_RE

X402_VERSION: Final = 2
_UINT_RE: Final = re.compile(r"^(0|[1-9][0-9]{0,77})$")
_CAIP2_RE: Final = re.compile(r"^[-a-z0-9]{3,8}:[-_a-zA-Z0-9]{1,32}$")
_MAX_UINT256: Final = 2**256 - 1


def _uint(v: str) -> str:
    if not _UINT_RE.fullmatch(v) or int(v) > _MAX_UINT256:
        raise ValueError("must be a decimal uint256 string")
    return v


def _address(v: str) -> str:
    if not ADDRESS_RE.fullmatch(v):
        raise ValueError("must be a 0x address")
    return v


def _bytes32(v: str) -> str:
    if not BYTES32_RE.fullmatch(v):
        raise ValueError("must be 0x + 32 bytes hex")
    return v


def _hex(v: str) -> str:
    if not HEX_RE.fullmatch(v) or len(v) > 2 + 2 * 4096:
        raise ValueError("must be 0x hex (<= 4096 bytes)")
    return v


def _caip2(v: str) -> str:
    if not _CAIP2_RE.fullmatch(v):
        raise ValueError("must be a CAIP-2 network id")
    return v


Uint = Annotated[str, AfterValidator(_uint)]
Address = Annotated[str, AfterValidator(_address)]
Bytes32 = Annotated[str, AfterValidator(_bytes32)]
HexBytes = Annotated[str, AfterValidator(_hex)]
Network = Annotated[str, AfterValidator(_caip2)]


class _Wire(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="allow", frozen=True)

    def wire(self) -> dict[str, Any]:
        """JSON-ready dict with wire names, optional fields left out when unset."""
        return self.model_dump(by_alias=True, exclude_none=True, mode="json")


class ResourceInfo(_Wire):
    url: str = Field(max_length=2048)
    description: str | None = Field(default=None, max_length=1024)
    mime_type: str | None = Field(default=None, max_length=128)
    service_name: str | None = Field(default=None, max_length=32)
    tags: list[Annotated[str, Field(max_length=32)]] | None = Field(default=None, max_length=5)
    icon_url: str | None = Field(default=None, max_length=2048)


class PaymentRequirements(_Wire):
    scheme: str = Field(max_length=32)
    network: Network
    amount: Uint
    asset: str = Field(max_length=64)
    pay_to: str = Field(max_length=64)
    max_timeout_seconds: int = Field(gt=0, le=86_400)
    extra: dict[str, Any] | None = None

    @property
    def amount_int(self) -> int:
        return int(self.amount)

    def extra_str(self, key: str) -> str | None:
        v = (self.extra or {}).get(key)
        return v if isinstance(v, str) else None


class PaymentRequired(_Wire):
    x402_version: Literal[2] = Field(default=2, alias="x402Version")
    error: str | None = Field(default=None, max_length=512)
    resource: ResourceInfo
    accepts: list[PaymentRequirements] = Field(min_length=1, max_length=16)
    extensions: dict[str, Any] | None = None


class PaymentPayload(_Wire):
    x402_version: int = Field(alias="x402Version")
    resource: ResourceInfo | None = None
    accepted: PaymentRequirements
    payload: dict[str, Any]
    extensions: dict[str, Any] | None = None


# ------------------------------------------------------------------ exact / EVM scheme payloads


class Eip3009Authorization(_Wire):
    from_: Address = Field(alias="from")
    to: Address
    value: Uint
    valid_after: Uint
    valid_before: Uint
    nonce: Bytes32


class ExactEip3009Payload(_Wire):
    signature: HexBytes
    authorization: Eip3009Authorization


class TokenPermissions(_Wire):
    token: Address
    amount: Uint


class Permit2Witness(_Wire):
    to: Address
    valid_after: Uint


class Permit2Authorization(_Wire):
    permitted: TokenPermissions
    from_: Address = Field(alias="from")
    spender: Address
    nonce: Uint
    deadline: Uint
    witness: Permit2Witness


class ExactPermit2Payload(_Wire):
    signature: HexBytes
    permit2_authorization: Permit2Authorization


# ------------------------------------------------------------------ facilitator API


class FacilitatorRequest(_Wire):
    """Body of POST /verify and POST /settle."""

    x402_version: int = Field(alias="x402Version")
    payment_payload: PaymentPayload
    payment_requirements: PaymentRequirements


class VerifyResponse(_Wire):
    is_valid: bool
    invalid_reason: str | None = None
    payer: str | None = None
    extensions: dict[str, Any] | None = None
    extra: dict[str, Any] | None = None


class SettleResponse(_Wire):
    success: bool
    error_reason: str | None = None
    payer: str | None = None
    transaction: str
    network: str
    amount: str | None = None
    extensions: dict[str, Any] | None = None


class SupportedKind(_Wire):
    x402_version: int = Field(alias="x402Version")
    scheme: str
    network: str
    extra: dict[str, Any] | None = None


class SupportedResponse(_Wire):
    kinds: list[SupportedKind]
    extensions: list[str]
    signers: dict[str, list[str]]
