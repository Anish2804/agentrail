from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from agentrail_shared.money import AmountFormatError, format_units, parse_units


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0", 0),
        ("1", 1_000_000),
        ("1.5", 1_500_000),
        ("0.000001", 1),
        ("500", 500_000_000),
        (" 2.25 ", 2_250_000),
    ],
)
def test_parse_units_valid(raw: str, expected: int) -> None:
    assert parse_units(raw) == expected


@pytest.mark.parametrize("raw", ["", "-1", "1.", ".5", "01", "1e6", "1.0000001", "NaN", "1,5"])
def test_parse_units_rejects(raw: str) -> None:
    with pytest.raises(AmountFormatError):
        parse_units(raw)


def test_parse_units_rejects_float() -> None:
    with pytest.raises(AmountFormatError):
        parse_units(1.5)  # type: ignore[arg-type]


def test_format_units_rejects_float_and_bool() -> None:
    with pytest.raises(AmountFormatError):
        format_units(1.5)  # type: ignore[arg-type]
    with pytest.raises(AmountFormatError):
        format_units(True)


@pytest.mark.parametrize("decimals", [-1, 37, True])
def test_invalid_decimals(decimals: int) -> None:
    with pytest.raises(AmountFormatError):
        parse_units("1", decimals)


@pytest.mark.parametrize(
    ("amount", "expected"), [(0, "0"), (1, "0.000001"), (1_500_000, "1.5"), (-2_250_000, "-2.25")]
)
def test_format_units(amount: int, expected: str) -> None:
    assert format_units(amount) == expected


def test_zero_decimals() -> None:
    assert format_units(42, 0) == "42"
    assert parse_units("42", 0) == 42


@given(st.integers(min_value=0, max_value=10**40), st.integers(min_value=0, max_value=36))
def test_round_trip(amount: int, decimals: int) -> None:
    assert parse_units(format_units(amount, decimals), decimals) == amount
