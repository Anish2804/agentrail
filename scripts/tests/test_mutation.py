"""The mutation runner: what it changes, and how it judges the outcome."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from scripts import mutation
from scripts.mutation import CONTRACTS, EQUIVALENT, TARGETS, Mutant, mutants, report

SOURCE = """contract C {
    uint256 constant MAX = 8;
    error Bad(uint256 a); // a < b
    function f(uint256 a, bool on) external returns (bool) {
        /* a == b */
        if (a > MAX && on) revert Bad(a);
        total += a;
        emit Seen("x < y");
        uint256 b = a + 32;
        if (b == 0) return (false, 0);
        return true;
    }
    function g() external;
}
"""


def changes(op: str) -> list[str]:
    return [m.changed for m in mutants("C.sol", SOURCE) if m.op == op]


def test_mutants_of_each_kind() -> None:
    assert changes("relational") == ["if (a >= MAX && on) revert Bad(a);", "if (b != 0) return (false, 0);"]
    assert changes("logical") == ["if (a > MAX || on) revert Bad(a);"]
    assert changes("condition") == ["if (false) revert Bad(a);", "if (false) return (false, 0);"]
    assert changes("arithmetic") == ["total -= a;", "uint256 b = a - 32;"]
    assert changes("boolean") == ["if (b == 0) return (true, 0);", "return false;"]
    assert changes("statement") == ["", ""]
    # what comes with `false` is never read, so it is not changed
    assert changes("number") == [
        "uint256 constant MAX = 9;",
        "uint256 b = a + 33;",
        "if (b == 1) return (false, 0);",
    ]


def test_every_mutant_differs_and_leaves_comments_alone() -> None:
    for m in mutants("C.sol", SOURCE):
        text = SOURCE[: m.start] + m.new + SOURCE[m.end :]
        assert text != SOURCE
        assert "// a < b" in text
        assert "/* a == b */" in text
        assert '"x < y"' in text or m.op == "statement"
        assert m.line == SOURCE.count("\n", 0, m.start) + 1


def test_real_contracts_have_mutants_and_known_equivalents_still_exist() -> None:
    keys = set()
    for f in TARGETS:
        found = mutants(f, (CONTRACTS / f).read_text())
        assert len(found) > 20
        keys |= {m.key for m in found}
    for e in json.loads(EQUIVALENT.read_text()):
        assert (e["file"], e["source"], e["mutant"]) in keys, f"no such mutant any more: {e}"
        assert len(e["reason"]) > 20


def test_report_separates_equivalent_from_open_survivors() -> None:
    a, b, c, d = (Mutant("C.sol", i, "op", i, i, "", f"s{i}", f"c{i}") for i in range(4))
    out = report(
        [(a, "killed", "test_x"), (b, "survived", ""), (c, "survived", ""), (d, "invalid", "")],
        {b.key: "the value is never read"},
    )
    assert out["total"] == {"killed": 1, "equivalent": 1, "survived": 1, "invalid": 1}
    assert out["score"] == 50.0
    assert [s["mutant"] for s in out["survivors"]] == ["c2"]  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("code", "text", "expected"),
    [
        (0, "", ("survived", "")),
        (1, "[FAIL: assertion failed] test_cap() (gas: 1)", ("killed", "test_cap")),
        (1, "Error: Compiler run failed:", ("invalid", "")),
    ],
)
def test_forge_outcomes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, code: int, text: str, expected: tuple[str, str]
) -> None:
    done = subprocess.CompletedProcess([], code, stdout=text, stderr="")
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: done)
    assert mutation.forge(tmp_path) == expected


def test_an_unexplained_forge_failure_is_not_a_kill(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    done = subprocess.CompletedProcess([], 1, stdout="", stderr="disk full")
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: done)
    with pytest.raises(RuntimeError, match="disk full"):
        mutation.forge(tmp_path)


def test_run_restores_the_file_and_needs_a_passing_baseline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    file = TARGETS[1]
    original = (CONTRACTS / file).read_text()
    todo = mutants(file, original)[:3]

    def fake(work: Path) -> tuple[str, str]:
        same = (work / file).read_text() == original
        return ("survived", "") if same else ("killed", "test_x")

    monkeypatch.setattr(mutation, "forge", fake)
    (tmp_path / "a").mkdir()
    assert [r[1] for r in mutation.run(todo, 2, tmp_path / "a")] == ["killed"] * 3
    for i in range(2):
        assert (tmp_path / "a" / str(i) / file).read_text() == original
    assert (CONTRACTS / file).read_text() == original

    monkeypatch.setattr(mutation, "forge", lambda _w: ("killed", "test_y"))
    (tmp_path / "b").mkdir()
    with pytest.raises(RuntimeError, match="without a mutation"):
        mutation.run(todo, 1, tmp_path / "b")


def test_list_and_shards_cover_every_mutant_once(capsys: pytest.CaptureFixture[str]) -> None:
    def listed(*args: str) -> list[str]:
        assert mutation.main(["--list", "--only", "RollingWindow", *args]) == 0
        return capsys.readouterr().out.splitlines()[:-1]

    parts = [listed("--shard", f"{i}/3") for i in (1, 2, 3)]
    assert sorted(line for part in parts for line in part) == sorted(listed())
