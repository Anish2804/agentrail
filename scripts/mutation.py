"""Mutation testing of the guardrail contracts (scorecard A6, ADR-057).

Changes one thing at a time in a scratch copy of the contracts (never in the working tree) and runs the
guardrail tests. A mutant that no test notices has survived: either a test is missing, or the change cannot
be observed. The second kind is listed with its reason in docs/security/mutation-equivalent.json; any other
survivor fails the run.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from multiprocessing.pool import ThreadPool
from pathlib import Path
from queue import SimpleQueue

ROOT = Path(__file__).resolve().parent.parent
CONTRACTS = ROOT / "packages/contracts"
EQUIVALENT = ROOT / "docs/security/mutation-equivalent.json"
TARGETS = (
    "src/libraries/ExecuteCallLib.sol",
    "src/libraries/RollingWindow.sol",
    "src/modules/SessionKeyValidator.sol",
    "src/modules/SpendGuardHook.sol",
)
# X402Vectors is left out: its addresses depend on the bytecode, so it would "kill" every mutant.
TESTS = (
    "test/{unit/{SessionCallShape,SessionKeyValidator,SpendGuardHook},"
    "fuzz/{Libraries,SessionFuzz,AccountFuzz},redteam/RedTeam}.t.sol"
)
TIMEOUT_S = 180

SWAPS = {
    "relational": {"<": "<=", "<=": "<", ">": ">=", ">=": ">", "==": "!=", "!=": "=="},
    "logical": {"&&": "||", "||": "&&"},
    "arithmetic": {"+": "-", "-": "+", "*": "/", "/": "*", "+=": "-=", "-=": "+="},
}
_SPACED = re.compile(r"(?<= )(<=|>=|==|!=|<|>|&&|\|\||\+=|-=|\+|-|\*|/)(?= )|(?<= )(&&|\|\|)$", re.M)
_BOOL = re.compile(r"\b(true|false)\b")
_NUMBER = re.compile(r"(?<![\w.(])(0x[0-9a-fA-F]{1,2}|\d+)\b(?! days)|(?<=\()(0x[0-9a-fA-F]{1,2}|[1-9]\d*)\b")
_STATEMENT = re.compile(
    r"^ +(?!return\b|revert\b|if\b|for\b|while\b|else\b)"
    r"(delete .*|emit .*|\+\+\w+|\w+(\[.*\]|\.\w+)* [+-]?= .*|\w+(\.\w+)?\(.*\));$",
    re.M,
)


@dataclass(frozen=True)
class Mutant:
    file: str
    line: int
    op: str
    start: int
    end: int
    new: str
    source: str  # the original line, trimmed
    changed: str  # the same line in the mutant

    @property
    def key(self) -> tuple[str, str, str]:
        """Without the line number, so an unrelated edit above does not lose the entry."""
        return (self.file, self.source, self.changed)


def blank_comments(text: str) -> str:
    """Comments and strings as spaces, at the same offsets."""

    def blank(m: re.Match[str]) -> str:
        return re.sub(r"[^\n]", " ", m.group())

    return re.sub(r'//[^\n]*|/\*.*?\*/|"[^"\n]*"', blank, text, flags=re.S)


def without_unread(code: str) -> str:
    """Hides numbers without effect: what comes with `false`, empty slices, and the end of a slice that is
    converted to a fixed size (one byte more is cut off again)."""
    code = re.sub(r"\(false, 0\)|\[0:0\]", lambda m: m.group().replace("0", " "), code)
    end = r"(?<=bytes)\d+\([\w.]+\[[^\]:]*:[^\]]*\]"
    return re.sub(end, lambda m: re.sub(r":.*", lambda e: " " * len(e.group()), m.group()), code)


def body_spans(code: str) -> Iterator[tuple[int, int]]:
    """Function bodies, and numeric constants."""
    for m in re.finditer(r"\bfunction\b[^;{]*\{", code):
        depth, i = 1, m.end()
        while depth:
            depth += {"{": 1, "}": -1}.get(code[i], 0)
            i += 1
        yield m.end(), i - 1
    for m in re.finditer(r"\bconstant \w+ = [\d_]+;", code):
        yield m.start(), m.end()


def closing(code: str, i: int) -> int:
    """Index of the parenthesis that closes the one at `i`."""
    depth = 0
    while True:
        depth += {"(": 1, ")": -1}.get(code[i], 0)
        if depth == 0:
            return i
        i += 1


def mutants(file: str, text: str) -> list[Mutant]:
    code = blank_comments(text)
    numbers = without_unread(code)
    found: dict[tuple[int, int, str], Mutant] = {}

    def add(op: str, start: int, end: int, new: str) -> None:
        a = text.rfind("\n", 0, start) + 1
        b = text.index("\n", end)
        changed = " ".join((text[a:start] + new + text[end:b]).split())
        m = Mutant(
            file, text.count("\n", 0, start) + 1, op, start, end, new, " ".join(text[a:b].split()), changed
        )
        found.setdefault((start, end, new), m)

    for lo, hi in body_spans(code):
        for m in _SPACED.finditer(code, lo, hi):
            for op, swap in SWAPS.items():
                if m.group() in swap:
                    add(op, m.start(), m.end(), swap[m.group()])
        for m in _BOOL.finditer(code, lo, hi):
            add("boolean", m.start(), m.end(), "false" if m.group() == "true" else "true")
        for m in _NUMBER.finditer(numbers, lo, hi):
            add("number", m.start(), m.end(), str(int(m.group(), 0) + 1))
        for m in re.finditer(r"\bif \(", code[lo:hi]):
            i = lo + m.end() - 1
            add("condition", i + 1, closing(code, i), "false")
        for m in _STATEMENT.finditer(code, lo, hi):
            add("statement", m.start() + len(m.group()) - len(m.group().lstrip()), m.end(), "")
    return sorted(found.values(), key=lambda x: (x.start, x.end, x.new))


def load_equivalent(path: Path = EQUIVALENT) -> dict[tuple[str, str, str], str]:
    return {(e["file"], e["source"], e["mutant"]): e["reason"] for e in json.loads(path.read_text())}


def forge(work: Path) -> tuple[str, str]:
    """Runs the tests: killed, survived, invalid (does not compile) or timeout, and the test that failed."""
    env = os.environ | {"FOUNDRY_PROFILE": "mutation"}
    cmd = ["forge", "test", "--match-path", TESTS, "--fail-fast"]
    try:
        r = subprocess.run(  # noqa: S603
            cmd, cwd=work, env=env, capture_output=True, text=True, timeout=TIMEOUT_S, check=False
        )
    except subprocess.TimeoutExpired:
        return "timeout", ""
    if r.returncode == 0:
        return "survived", ""
    failed = re.search(r"^\[FAIL.*?\] (\w+)", r.stdout, re.M)
    if failed:
        return "killed", failed.group(1)
    if "Compiler run failed" in r.stdout + r.stderr:
        return "invalid", ""
    raise RuntimeError(f"forge failed for another reason:\n{(r.stdout + r.stderr)[-2000:]}")


def prepare(work: Path) -> None:
    for name in ("src", "test", "script"):
        shutil.copytree(CONTRACTS / name, work / name)
    for name in ("foundry.toml", "remappings.txt"):
        if (CONTRACTS / name).exists():
            shutil.copy(CONTRACTS / name, work / name)
    for name in ("deployments", "e2e-out"):
        (work / name).mkdir()
    (work / "lib").symlink_to(CONTRACTS / "lib")


def run(todo: list[Mutant], jobs: int, tmp: Path) -> list[tuple[Mutant, str, str]]:
    first = tmp / "0"
    first.mkdir()
    prepare(first)
    status, test = forge(first)
    if status != "survived":
        raise RuntimeError(f"the tests do not pass without a mutation: {status} {test}")
    free: SimpleQueue[Path] = SimpleQueue()
    free.put(first)
    for i in range(1, jobs):
        shutil.copytree(first, tmp / str(i), symlinks=True)
        free.put(tmp / str(i))
    done = 0

    def one(m: Mutant) -> tuple[Mutant, str, str]:
        nonlocal done
        work = free.get()
        path = work / m.file
        text = path.read_text()
        try:
            path.write_text(text[: m.start] + m.new + text[m.end :])
            status, test = forge(work)
        finally:
            path.write_text(text)
            free.put(work)
        done += 1
        print(
            f"{done}/{len(todo)} {status:9} {m.file.rsplit('/')[-1]}:{m.line} {m.op}: {m.changed}", flush=True
        )
        return m, status, test

    with ThreadPool(jobs) as pool:
        return pool.map(one, todo, chunksize=1)


def report(
    results: list[tuple[Mutant, str, str]], equivalent: dict[tuple[str, str, str], str]
) -> dict[str, object]:
    files: dict[str, Counter[str]] = {}
    open_, killers = [], Counter[str]()
    for m, status, test in results:
        same = status == "survived" and m.key in equivalent
        files.setdefault(m.file, Counter())["equivalent" if same else status] += 1
        if status == "survived" and not same:
            open_.append(
                {"file": m.file, "line": m.line, "op": m.op, "source": m.source, "mutant": m.changed}
            )
        if test:
            killers[test] += 1
    total = sum(files.values(), Counter[str]())
    caught = total["killed"] + total["timeout"]
    return {
        "score": round(100 * caught / max(1, caught + total["survived"]), 1),
        "total": dict(total),
        "files": {f: dict(c) for f, c in files.items()},
        "survivors": open_,
        "killers": dict(killers.most_common(10)),
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--jobs", type=int, default=2)
    p.add_argument("--only", default="", help="part of a file name")
    p.add_argument("--lines", default="", help="for example 100-140")
    p.add_argument("--shard", default="1/1", help="i/n: every n-th mutant, starting with the i-th")
    p.add_argument("--list", action="store_true", help="show the mutants and stop")
    p.add_argument("--out", type=Path, default=ROOT / "e2e-out/mutation.json")
    a = p.parse_args(argv)
    todo = [m for f in TARGETS if a.only in f for m in mutants(f, (CONTRACTS / f).read_text())]
    if a.lines:
        lo, hi = (int(x) for x in a.lines.split("-"))
        todo = [m for m in todo if lo <= m.line <= hi]
    i, n = (int(x) for x in a.shard.split("/"))
    todo = todo[i - 1 :: n]
    if a.list:
        for m in todo:
            print(f"{m.file}:{m.line} {m.op}: {m.source}  ->  {m.changed}")
        print(len(todo), "mutants")
        return 0
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="agentrail-mutation-") as tmp:
        results = run(todo, a.jobs, Path(tmp))
    out = report(results, load_equivalent())
    a.out.parent.mkdir(exist_ok=True)
    a.out.write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps({k: out[k] for k in ("score", "total", "files", "survivors")}, indent=2))
    print(f"mutation: {len(todo)} mutants in {time.monotonic() - start:.0f} s; report: {a.out}")
    return 1 if out["survivors"] else 0


if __name__ == "__main__":
    sys.exit(main())
