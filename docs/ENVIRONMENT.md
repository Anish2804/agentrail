# Environment: what runs where

The dev laptop is for development only, never for benchmarks. This machine limit changes **where** things run, never **what** gets built.

| Machine | Spec | Runs |
|---|---|---|
| Dev laptop | Windows + WSL2 Ubuntu, ~4.8 GiB RAM visible to WSL, 4 vCPU, 8 GiB swap; shared with 2 other Claude Code sessions | writing code, unit tests, lite stack, short fuzz (256 / invariants 64×15), smoke tests |
| GitHub Actions (ubuntu-24.04) | 4 vCPU / 16 GB standard runner | full test suites, full-depth fuzz (≥10k) and invariants (≥1k×50), coverage, Slither/Aderyn, mutation testing, gas snapshots, Lighthouse CI, bundle budgets, axe, visual regression, e2e on lite stacks, gitleaks, audits, Trivy |
| Benchmark machine (short-lived, **only with reviewer approval**) | see BENCHMARK_PLAN.md | latency/throughput benchmarks, k6 load, soak, heavy chaos |

## Laptop rules
1. `make up` = lite profile only. Start extra services only when the task needs them; `make down` after.
2. Docker Engine inside WSL, repos under `~/` (never `/mnt/c`).
3. `scripts/check-mem.sh` before heavy commands (run automatically by `make up`): stop if < 1.5 GiB available.
4. Never two heavy jobs at once (e.g. forge fork tests while the stack is up and the web build is running).
5. Foundry `local` profile for short fuzz; `ci` profile only in CI.
6. Only stop containers or volumes this project created (`agentrail-*`).

## Measured on the laptop (Phase 0, 2026-12-13)
- Lite stack resident memory: anvil 35 MiB, postgres 80 MiB, redis 68 MiB (≈ 183 MiB total).
- `make up`: 225 s cold (image pulls, network-bound), 6.6 s warm.
- Peak during Phase 0: forge build of EntryPoint + OZ under via_ir finished in 12 s wall; lowest sampled available memory was 2.8 GiB (with the lite stack up).
