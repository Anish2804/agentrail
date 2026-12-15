"""HTTP transport encoding (specs/transports-v2/http.md): base64 JSON in the PAYMENT-REQUIRED,
PAYMENT-SIGNATURE and PAYMENT-RESPONSE headers."""

from __future__ import annotations

import base64
import binascii
import json
from typing import Final

from pydantic import BaseModel, ValidationError

from agentrail_shared.x402.models import _Wire

PAYMENT_REQUIRED: Final = "PAYMENT-REQUIRED"
PAYMENT_SIGNATURE: Final = "PAYMENT-SIGNATURE"
PAYMENT_RESPONSE: Final = "PAYMENT-RESPONSE"
MAX_HEADER_BYTES: Final = 16 * 1024


class HeaderDecodeError(ValueError):
    """The header is not base64 JSON of the expected object (maps to HTTP 400 / `invalid_payload`)."""


def encode_header(obj: _Wire) -> str:
    raw = json.dumps(obj.wire(), separators=(",", ":"), sort_keys=False).encode()
    return base64.b64encode(raw).decode("ascii")


def decode_header[T: BaseModel](value: str, model: type[T]) -> T:
    if len(value) > MAX_HEADER_BYTES:
        raise HeaderDecodeError("header too large")
    try:
        raw = base64.b64decode(value.strip(), validate=True)
        return model.model_validate(json.loads(raw))
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise HeaderDecodeError("not base64-encoded JSON") from e
    except ValidationError as e:
        raise HeaderDecodeError(f"invalid {model.__name__}: {e.error_count()} error(s)") from e
