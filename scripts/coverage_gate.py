"""Contract coverage gate over an lcov report produced by `forge coverage --report lcov`.

    python -m scripts.coverage_gate <lcov.info>

Targets (project brief, section 10.5.A): line AND branch coverage >= 95% on each core contract,
>= 90% line coverage over all contracts in src/. Core contracts are listed explicitly so a new core
contract is added here deliberately when it lands.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

CORE = (
    "src/core/AgentAccount.sol",
    "src/core/AgentAccountFactory.sol",
    "src/modules/PasskeyValidator.sol",
    "src/modules/SessionKeyValidator.sol",
    "src/modules/SpendGuardHook.sol",
    "src/modules/RecoveryExecutor.sol",
    "src/libraries/ExecuteCallLib.sol",
    "src/libraries/RollingWindow.sol",
    "src/compute/ComputeMarketplace.sol",
    "src/paymaster/AgentPaymaster.sol",
)
CORE_MIN = 95.0
OVERALL_MIN = 90.0


@dataclass
class FileCov:
    lines_hit: int = 0
    lines_found: int = 0
    branches_hit: int = 0
    branches_found: int = 0

    @staticmethod
    def pct(hit: int, found: int) -> float:
        return 100.0 if found == 0 else 100.0 * hit / found

    @property
    def lines(self) -> float:
        return self.pct(self.lines_hit, self.lines_found)

    @property
    def branches(self) -> float:
        return self.pct(self.branches_hit, self.branches_found)


def parse_lcov(text: str) -> dict[str, FileCov]:
    files: dict[str, FileCov] = {}
    current: FileCov | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("SF:"):
            current = files.setdefault(line[3:], FileCov())
        elif current is None:
            continue
        elif line.startswith("LF:"):
            current.lines_found = int(line[3:])
        elif line.startswith("LH:"):
            current.lines_hit = int(line[3:])
        elif line.startswith("BRF:"):
            current.branches_found = int(line[4:])
        elif line.startswith("BRH:"):
            current.branches_hit = int(line[4:])
        elif line == "end_of_record":
            current = None
    return files


def evaluate(files: dict[str, FileCov]) -> list[str]:
    failures: list[str] = []
    src = {k: v for k, v in files.items() if k.startswith("src/")}
    for name in CORE:
        cov = src.get(name)
        if cov is None:
            failures.append(f"{name}: missing from coverage report")
            continue
        if cov.lines < CORE_MIN:
            failures.append(f"{name}: lines {cov.lines:.2f}% < {CORE_MIN}%")
        if cov.branches < CORE_MIN:
            failures.append(f"{name}: branches {cov.branches:.2f}% < {CORE_MIN}%")
    hit = sum(c.lines_hit for c in src.values())
    found = sum(c.lines_found for c in src.values())
    overall = FileCov.pct(hit, found)
    if overall < OVERALL_MIN:
        failures.append(f"overall src/ lines {overall:.2f}% < {OVERALL_MIN}%")
    return failures


def main(argv: list[str]) -> int:
    files = parse_lcov(Path(argv[1]).read_text())
    for name, cov in sorted(files.items()):
        if name.startswith("src/"):
            print(f"{name:40s} lines {cov.lines:6.2f}%  branches {cov.branches:6.2f}%")
    failures = evaluate(files)
    for f in failures:
        print(f"COVERAGE FAIL {f}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
