"""Integer-only money helpers.

AgentRail never represents money as a float. Every amount is an ``int`` in the token's
base units (USDC has 6 decimals). Floats are rejected at the type and runtime level.
"""

from __future__ import annotations

import re
from typing import Final

USDC_DECIMALS: Final = 6
_MAX_DECIMALS: Final = 36
_DECIMAL_RE: Final = re.compile(r"^(0|[1-9]\d*)(?:\.(\d+))?$")


class AmountFormatError(ValueError):
    """Raised when an amount string or decimals value is not acceptable."""


def _check_decimals(decimals: int) -> None:
    if isinstance(decimals, bool) or not isinstance(decimals, int) or not 0 <= decimals <= _MAX_DECIMALS:
        raise AmountFormatError(f"invalid decimals: {decimals!r}")


def parse_units(value: str, decimals: int = USDC_DECIMALS) -> int:
    """Parse a decimal string ("1.5") into base units (1_500_000). Rejects excess precision."""
    _check_decimals(decimals)
    if not isinstance(value, str):
        raise AmountFormatError(f"amount must be a decimal string, got {type(value).__name__}")
    match = _DECIMAL_RE.fullmatch(value.strip())
    if match is None:
        raise AmountFormatError(f"not a non-negative decimal string: {value!r}")
    whole, frac = match.group(1), match.group(2) or ""
    if len(frac) > decimals:
        raise AmountFormatError(f"{value!r} has more than {decimals} fractional digits")
    scale: int = 10**decimals
    return int(whole) * scale + int(frac.ljust(decimals, "0") or "0")


def format_units(amount: int, decimals: int = USDC_DECIMALS) -> str:
    """Format base units as an exact decimal string (no rounding, trailing zeros trimmed)."""
    _check_decimals(decimals)
    if isinstance(amount, bool) or not isinstance(amount, int):
        raise AmountFormatError(f"amount must be int base units, got {type(amount).__name__}")
    sign = "-" if amount < 0 else ""
    scale: int = 10**decimals
    whole, frac = divmod(abs(amount), scale)
    frac_str = str(frac).rjust(decimals, "0").rstrip("0") if decimals else ""
    return f"{sign}{whole}{'.' + frac_str if frac_str else ''}"
