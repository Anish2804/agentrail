# @agentrail/bundler

Two services, plus the Phase 3 gate driver.

## Bundler (`src/bundler`, Phase 3b): ERC-4337 v0.7 with ERC-7562 validation

Port 14337 locally (`make up-gasless`). Local Anvil only for now (ADR-034).

* **RPC:** `eth_sendUserOperation`, `eth_estimateUserOperationGas` (with state override), `eth_getUserOperationReceipt`,
  `eth_getUserOperationByHash`, `eth_supportedEntryPoints`, `eth_chainId`; `debug_bundler_*` (clearState, dumpMempool,
  sendBundleNow, setBundlingMode, dumpReputation, setReputation) only with `BUNDLER_DEBUG_METHODS=true`.
  `GET /health`, `GET /metrics` (Prometheus).
* **Validation:** `EntryPointSimulations` via state override (`infra/bundler/`, reproducible with `make simulations`),
  traced with our own tracer; ERC-7562 opcode, storage, stake and EntryPoint-call rules; errors with the ERC-7769
  codes and the rule ids in `error.data`. OP-012 is checked as GAS data flow (ADR-035).
* **Mempool / reputation / bundling:** fee-bump replacement (+10%), per-sender and per-entity limits, ERC-7562
  reputation; revalidation before each bundle, FailedOp handling with entity blame, same-nonce fee bumps (+12.5%) for
  stuck bundles.
* **Config:** `BUNDLER_*` (`src/bundler/config.ts`); `BUNDLER_EXECUTOR_KEY` is never logged.

## Sponsor (`src/sponsor`, Phase 3a): AgentPaymaster sponsor RPC (ERC-7677)

`pm_getPaymasterStubData`, `pm_getPaymasterData`, port 14338. It signs EIP-712 sponsorships after its checks:
AgentRail sender, rate limits, cooldown after failed sponsored ops, per-op cost cap, paymaster pause, TOKEN-mode
allowance, and for agent ops the session-window mirror that refuses over-cap ops (T10). See ADR-031.
Context: `{ "mode": "sponsored" | "token", "sessionSigner": "0x..." }` (`sessionSigner` required for agent ops).

## Gate driver

`src/e2e/phase3.ts`: steps 1-6 run against any bundler (`make e2e` locally, `make gate-phase3` on Base Sepolia with
Alto); steps 7-10 run when the bundler exposes `debug_bundler_*` (the AgentRail bundler on Anvil).
