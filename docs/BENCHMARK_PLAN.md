# Benchmark Plan

Public latency/throughput/load numbers come **only** from a dedicated benchmark machine. Nothing is bought or started without
the reviewer's approval of the cost estimate below.

## Metrics that need the benchmark machine
B2 (sendUserOperation latency), B3 (userOps/sec), C1 (/verify latency), C3 (verify RPS), C4 (10k concurrent duplicates),
C5/G1 (failure injection, recovery time), D4 (policy decision latency), E1/E2 (compute throughput, queue latency),
F3/F4 (API p95 under k6, error rate), F10 (30-min soak). Base Sepolia end-to-end numbers (B4, B5, C2) are network-bound and are
measured from the same machine for consistent client location.

Correctness, coverage, mutation, gas and static-analysis numbers may come from CI or the laptop.

## Recommended machine
- Dedicated (non-burstable) x86 VM, **8 vCPU / 32 GB RAM**, NVMe, Ubuntu 24.04 LTS, same region for every run.
- Examples: AWS `c7i.2xlarge` / `m7i.2xlarge`, Hetzner CCX33, or an 8-core GitHub Codespace.
- **Cost estimate: about 6-10 machine-hours total, roughly US$5-15** at typical on-demand prices. Prices are approximate:
  confirm current pricing when asking for approval.

## Run procedure (`make bench`, implemented from Phase 3)
1. Pre-flight (below), then record `lscpu`, `free -h`, kernel, Docker version, git SHA.
2. CPU governor `performance`; disable turbo where the platform allows; pin load generator and system under test to separate cores (`taskset`).
3. Warm-up run (discarded), then **≥ 5 repeated runs** per benchmark; report median of runs, p50/p95/p99, and variance (stddev / IQR).
   Load: `VERIFY_RPS=500 READ_RPS=100 DURATION=60s make load` (k6 at a constant rate; raise it until requests are dropped).
4. Order: contracts gas (deterministic) -> bundler -> facilitator verify -> 402 e2e (Base Sepolia) -> policy engine -> compute -> API k6 -> chaos -> soak.
5. Raw outputs to `benchmarks/results/raw/<date>/` (gitignored), summaries to `benchmarks/results/<date>.json`, then `make scorecard`.

## Pre-flight checklist (so paid time is not wasted)
- [ ] All benchmark scripts ran end to end on the laptop at tiny scale the same day
- [ ] Base Sepolia faucet funds present (ETH for paymaster/facilitator, test USDC); RPC key with enough rate limit
- [ ] Images pre-built and pushed (no builds on the paid machine)
- [ ] `.env` for the machine prepared (testnet keys only), secrets never written into results
- [ ] Exact commands written in docs/BENCHMARKS.md before starting
- [ ] Teardown command ready; machine is destroyed after the run
