from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import scripts.scorecard as sc
from scripts.scorecard import METRICS, ScorecardError, render, validate


def _m(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"id": "X1", "section": "S", "metric": "m", "target": "t", "phase": 0}
    return base | kw


def test_unmeasured_renders_as_not_yet_measured() -> None:
    assert "_not yet measured_" in render([_m()])


def test_retired_metric_gives_its_reason_and_is_not_counted() -> None:
    retired = _m(retired="the tool is gone")
    validate([retired])
    out = render([retired, _m(id="X2")])
    assert "_retired: the tool is gone_" in out
    assert "0/1 metrics measured" in out
    with pytest.raises(ScorecardError, match="retired"):
        validate([retired | {"value": "0", "env": "ci", "date": "2026-12-13", "command": "x", "samples": 1}])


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


def test_validate_reports_missing_required_fields() -> None:
    with pytest.raises(ScorecardError, match="missing"):
        validate([{"id": "X"}])


def _point_at(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, metrics: list[dict[str, Any]]) -> Path:
    src = tmp_path / "metrics.json"
    src.write_text(json.dumps({"metrics": metrics}))
    out = tmp_path / "SCORECARD.md"
    monkeypatch.setattr(sc, "METRICS", src)
    monkeypatch.setattr(sc, "OUT", out)
    monkeypatch.setattr(sc, "ROOT", tmp_path)
    return out


def test_main_writes_then_check_detects_staleness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = _point_at(tmp_path, monkeypatch, [_m()])
    assert sc.main(["x", "--check"]) == 1  # not generated yet
    assert sc.main(["x"]) == 0
    assert sc.main(["x", "--check"]) == 0
    out.write_text("edited by hand")
    assert sc.main(["x", "--check"]) == 1


def test_main_rejects_invalid_metrics(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _point_at(tmp_path, monkeypatch, [_m(value="1 ms")])
    assert sc.main(["x"]) == 1
