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
    for source, contract, wanted in abis.INDEXED.values():
        d = tmp / source
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{contract}.json"
        events: list[dict[str, object]] = json.loads(path.read_text())["abi"] if path.exists() else []
        inputs = [{"name": "who", "type": "address", "indexed": True, "internalType": "address"}]
        events += [
            {"type": "event", "name": n, "inputs": inputs, "anonymous": False} for n in wanted or {"Any"}
        ]
        path.write_text(json.dumps({"abi": events}))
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
    events = tmp_path / "events.json"
    monkeypatch.setattr(abis, "EVENTS_TARGET", events)
    monkeypatch.setattr(abis, "ROOT", tmp_path)
    assert abis.main(["abis", "check"]) == 1  # missing
    assert abis.main(["abis", "build"]) == 0
    assert abis.main(["abis", "check"]) == 0
    target.write_text(target.read_text() + "// drift\n")
    assert abis.main(["abis", "check"]) == 1
    assert abis.main(["abis", "build"]) == 0
    events.write_text("{}")
    assert abis.main(["abis", "check"]) == 1


def test_events_keep_only_what_the_indexer_needs(tmp_path: Path) -> None:
    out = _fake_out(tmp_path)
    kinds = json.loads(abis.render_events(out))
    assert set(kinds) == set(abis.INDEXED)
    assert [e["name"] for e in kinds["Token"]] == ["Transfer"]
    assert kinds["Token"][0]["inputs"] == [{"name": "who", "type": "address", "indexed": True}]
    (out / "MockUSDC.sol" / "MockUSDC.json").write_text(json.dumps({"abi": []}))
    with pytest.raises(SystemExit, match="Transfer"):
        abis.render_events(out)
