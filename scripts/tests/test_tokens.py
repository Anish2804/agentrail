from __future__ import annotations

import json

import pytest

from scripts.design.tokens import ROOT, TOKENS, contrast_failures, contrast_ratio, relative_luminance


def test_known_contrast_values() -> None:
    assert contrast_ratio("#000000", "#FFFFFF") == pytest.approx(21.0)
    assert contrast_ratio("#FFFFFF", "#FFFFFF") == pytest.approx(1.0)
    # WebAIM reference: #767676 on white is the classic 4.54:1 AA threshold color.
    assert contrast_ratio("#767676", "#FFFFFF") == pytest.approx(4.54, abs=0.01)


def test_rejects_non_hex() -> None:
    with pytest.raises(ValueError, match="RRGGBB"):
        relative_luminance("#FFF")


def test_shipped_tokens_pass_every_contrast_pair() -> None:
    assert contrast_failures(json.loads(TOKENS.read_text())) == []


def test_failure_is_reported() -> None:
    tokens = json.loads(TOKENS.read_text())
    tokens["color"]["dark"]["text-primary"] = tokens["color"]["dark"]["bg-canvas"]
    assert any("text-primary on bg-canvas" in f for f in contrast_failures(tokens))


def test_tailwind_bridge_covers_every_color_token() -> None:
    theme = (ROOT / "apps/web/src/styles/theme.css").read_text()
    tokens = json.loads(TOKENS.read_text())
    for name in tokens["color"]["dark"]:
        assert f"--color-{name}: var(--ar-color-{name});" in theme, name
    assert set(tokens["color"]["dark"]) == set(tokens["color"]["light"]), "themes must define the same tokens"
