"""THREAT_MODEL.md may only cite evidence that exists: a renamed test or make target fails here."""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TESTS = (
    "services/*/tests/*.py",
    "scripts/**/*.py",
    "scripts/**/*.sh",
    "packages/contracts/test/**/*.sol",
    "packages/*/test/*.ts",
    "apps/web/test/*.ts",
    "apps/web/e2e/*.mjs",
    ".github/workflows/*.yml",
)
COLUMNS = 6


def rows() -> list[list[str]]:
    lines = (ROOT / "THREAT_MODEL.md").read_text().splitlines()
    return [[c.strip() for c in x.strip("|").split(" | ")] for x in lines if re.match(r"\| T\d+ ", x)]


ROWS = rows()


@pytest.fixture(scope="module")
def tests() -> tuple[set[str], set[str]]:
    """(names of the test files, every identifier in them), without this file."""
    files = [p for g in TESTS for p in ROOT.glob(g) if p != Path(__file__).resolve()]
    return {p.name for p in files}, {w for p in files for w in re.findall(r"\w+", p.read_text())}


def test_numbered_without_gaps() -> None:
    assert [r[0] for r in ROWS] == [f"T{i}" for i in range(1, len(ROWS) + 1)]


@pytest.mark.parametrize("row", ROWS, ids=lambda r: r[0])
def test_evidence_exists(row: list[str], tests: tuple[set[str], set[str]]) -> None:
    assert len(row) == COLUMNS
    assert re.fullmatch(r"[STRIDE](, [STRIDE])*", row[2])
    names, words = tests
    targets = set(re.findall(r"^([\w-]+):", (ROOT / "Makefile").read_text(), re.M))
    cited = re.findall(r"`([^`]+)`", row[4])
    assert cited, "no evidence that can be checked"
    for c in cited:
        if c.startswith("make "):
            assert c.split()[1] in targets, c
        elif "." in c:
            assert Path(c).name in names, c
        else:
            assert fnmatch.filter(words, c), c
