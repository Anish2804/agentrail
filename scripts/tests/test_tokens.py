from __future__ import annotations

import json
from pathlib import Path

import pytest

import scripts.design.tokens as tokens_mod
from scripts.design.tokens import (
    ROOT,
    TOKENS,
    contrast_failures,
    contrast_ratio,
    relative_luminance,
    render_css,
)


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


def test_render_css_has_both_themes_and_reduced_motion() -> None:
    css = render_css(json.loads(TOKENS.read_text()))
    assert ":root {" in css
    assert ":root[data-theme=light]" in css
    assert ":root:not([data-theme])" in css
    assert "@media (prefers-reduced-motion: reduce)" in css
    assert "--ar-duration-slow: 0ms;" in css
    assert "$comment" not in css


def test_main_build_then_check_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "styles" / "tokens.css"
    monkeypatch.setattr(tokens_mod, "CSS_OUT", out)
    monkeypatch.setattr(tokens_mod, "ROOT", tmp_path)
    assert tokens_mod.main(["x", "build"]) == 0
    assert out.exists()
    assert tokens_mod.main(["x", "check"]) == 0
    out.write_text(out.read_text() + "/* drift */")
    assert tokens_mod.main(["x", "check"]) == 1


def test_main_check_fails_when_missing_and_on_unknown_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tokens_mod, "CSS_OUT", tmp_path / "missing.css")
    assert tokens_mod.main(["x", "check"]) == 1
    assert tokens_mod.main(["x", "bogus"]) == 2


def test_main_fails_on_contrast_violation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bad = json.loads(TOKENS.read_text())
    bad["color"]["dark"]["text-secondary"] = bad["color"]["dark"]["bg-canvas"]
    src = tmp_path / "tokens.json"
    src.write_text(json.dumps(bad))
    monkeypatch.setattr(tokens_mod, "TOKENS", src)
    monkeypatch.setattr(tokens_mod, "CSS_OUT", tmp_path / "t.css")
    monkeypatch.setattr(tokens_mod, "ROOT", tmp_path)
    assert tokens_mod.main(["x", "build"]) == 1
