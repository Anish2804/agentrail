# Final review

**Final pass, 2026-12-24.** Our own assessment, not an outside audit. A score is a judgement; the evidence and the gaps next to it are what counts.
The first pass (10a) was made the same day, before anything was hosted.

**In short:** the system is built, tested and live on Base Sepolia with test money. It is not ready for real money, and it has no latency or load
numbers, because the project may not cost anything (ADR-065).

| Area | Score | Evidence | Missing for a 10 |
|---|---|---|---|
| Smart contracts | 8 | coverage, fuzzing and invariants (A1 to A5), Slither (A7), mutation testing (A6); deployed code equals the source | outside audit; mutation testing of account core, recovery, paymaster, marketplace |
| Security | 7 | THREAT_MODEL.md with checked evidence, red team (D1), secret scan (G2), gateway with limits in front of the live services | the list "Must be closed before real money" in THREAT_MODEL.md; image scan (G3) |
| Backend | 7 | chaos suite (C5, G1), exactly-once settlement, restart tests, live payments | latency and load (C1, C3, F3, F4), the run with 10,000 duplicates (C4), overall coverage (F1) |
| Agents | 7 | 108 red-team cases (D1), 60 of 60 mock tasks (D2), live payments and jobs with a scripted agent | no run with a real LLM (D3, user decision); the agent pays its own gas for compute jobs |
| Compute | 6 | disputes gate, cheat detection (E3, E4), a container per job, live jobs checked by the challenger | LLM serving on a GPU; independent verifiers; gVisor tested; throughput (E1, E2) |
| Frontend UX | 8 | passkey flows tested in a real browser and used on the live site, no axe findings (F8) | recovery page; no test with real users. The owner took "Review" for the last step twice |
| Frontend performance | 7 | size limits per route in CI (F7) | Lighthouse and web vitals on the benchmark machine (F5, F6); the start page has 1 KB of script budget left |
| DevOps | 7 | all gates in CI in 11 min 14 s (G5), runbooks, one-command local stack, hosted for free, outside monitor | one laptop runs every live service; payment and compute services are not monitored |
| Documentation | 8 | 67 decisions, runbooks, threat model, scorecard | - |

## Release checklist
| Item | State |
|---|---|
| Contracts deployed, equal to the source, verified on Basescan | yes |
| Phase 3 and 4 gates on that deployment | yes (docs/evidence) |
| Public console and services | yes, while the laptop is on |
| Owner creates an account and grants an agent key on the live site | yes |
| Agent pays an API and buys a compute job on the live site | yes |
| Kill switch | tested in a browser and on-chain on the local chain; not yet used on the live site |
| Cheating worker slashed | on the local chain and on a private fork of Base Sepolia; not on Base Sepolia itself |
| Alerts | the console, tunnel, gateway and indexer |
| Latency, throughput, recovery times | not measured (needs a dedicated machine) |
| Real LLM, LLM serving on a GPU | not done (cost) |

## If the project continues
1. Everything under "Must be closed before real money", an outside audit first.
2. A small server instead of the laptop, then the benchmark plan (docs/BENCHMARK_PLAN.md).
3. The account page: a recovery page, and a review dialog that makes clear that nothing is saved before the signature.
