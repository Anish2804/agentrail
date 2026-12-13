from __future__ import annotations

from pathlib import Path

from scripts.coverage_gate import CORE, FileCov, evaluate, main, parse_lcov


def _record(name: str, lh: int, lf: int, brh: int, brf: int) -> str:
    return f"SF:{name}\nDA:1,1\nLF:{lf}\nLH:{lh}\nBRF:{brf}\nBRH:{brh}\nend_of_record\n"


def _all_core(lh: int = 100, brh: int = 100) -> str:
    return "".join(_record(n, lh, 100, brh, 100) for n in CORE)


def test_parse_lcov() -> None:
    files = parse_lcov("TN:\n" + _record("src/a.sol", 9, 10, 1, 2) + "LF:5\n")
    assert files["src/a.sol"].lines == 90.0
    assert files["src/a.sol"].branches == 50.0


def test_empty_counts_are_full() -> None:
    assert FileCov().lines == 100.0


def test_passes_when_targets_met() -> None:
    assert evaluate(parse_lcov(_all_core(96, 95) + _record("test/x.sol", 0, 50, 0, 0))) == []


def test_fails_on_core_lines_branches_and_missing() -> None:
    text = _record(CORE[0], 90, 100, 80, 100)
    failures = evaluate(parse_lcov(text))
    assert any("lines 90.00%" in f for f in failures)
    assert any("branches 80.00%" in f for f in failures)
    assert any("missing" in f for f in failures)


def test_fails_on_overall() -> None:
    failures = evaluate(parse_lcov(_all_core() + _record("src/mocks/M.sol", 0, 1000, 0, 0)))
    assert any("overall" in f for f in failures)


def test_main(tmp_path: Path) -> None:
    good = tmp_path / "good.info"
    good.write_text(_all_core())
    assert main(["x", str(good)]) == 0
    bad = tmp_path / "bad.info"
    bad.write_text(_record(CORE[0], 1, 100, 1, 100))
    assert main(["x", str(bad)]) == 1
