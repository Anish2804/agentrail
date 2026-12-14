from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.sdk import abis


def _fake_out(tmp: Path) -> Path:
    for source, contract in abis.CONTRACTS:
        d = tmp / source
        d.mkdir(parents=True, exist_ok=True)
        abi = [{"type": "function", "name": f"f{contract}", "inputs": [], "outputs": []}]
        (d / f"{contract}.json").write_text(json.dumps({"abi": abi}))
    return tmp


def test_render_names_every_contract_as_const(tmp_path: Path) -> None:
    text = abis.render(_fake_out(tmp_path))
    assert "export const agentAccountAbi = [" in text
    assert "export const mockUSDCAbi = [" in text
    assert text.count("as const;") == len(abis.CONTRACTS)
    assert text.startswith("// GENERATED")


def test_build_then_check_round_trip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = _fake_out(tmp_path / "out")
    target = tmp_path / "abis.ts"
    monkeypatch.setattr(abis, "OUT_DIR", out)
    monkeypatch.setattr(abis, "TARGET", target)
    monkeypatch.setattr(abis, "ROOT", tmp_path)
    assert abis.main(["abis", "check"]) == 1  # missing
    assert abis.main(["abis", "build"]) == 0
    assert abis.main(["abis", "check"]) == 0
    target.write_text(target.read_text() + "// drift\n")
    assert abis.main(["abis", "check"]) == 1
