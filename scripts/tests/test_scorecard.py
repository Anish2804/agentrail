from __future__ import annotations

import json
from typing import Any

import pytest

from scripts.scorecard import METRICS, ScorecardError, render, validate


def _m(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"id": "X1", "section": "S", "metric": "m", "target": "t", "phase": 0}
    return base | kw


def test_unmeasured_renders_as_not_yet_measured() -> None:
    assert "_not yet measured_" in render([_m()])


def test_measured_requires_provenance() -> None:
    with pytest.raises(ScorecardError, match="without"):
        validate([_m(value="12 ms")])


def test_rejects_unknown_env_and_duplicates() -> None:
    full = {"value": "1", "env": "my-mac", "date": "2026-12-13", "command": "make x", "samples": 1}
    with pytest.raises(ScorecardError, match="unknown env"):
        validate([_m(**full)])
    with pytest.raises(ScorecardError, match="duplicate"):
        validate([_m(), _m()])


def test_dev_laptop_values_are_labelled_not_public() -> None:
    m = _m(value="6.6 s", env="dev-laptop", date="2026-12-13", command="make up", samples=1)
    out = render([m])
    assert "dev laptop, not public" in out
    assert "0 eligible for public use" in out


def test_shipped_metrics_are_valid() -> None:
    validate(json.loads(METRICS.read_text())["metrics"])
