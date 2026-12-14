# @agentrail/bundler

**Phase 3a (done): sponsor RPC.** `src/sponsor` is the AgentPaymaster sponsor service, ERC-7677
(`pm_getPaymasterStubData`, `pm_getPaymasterData`), default port 14338. It signs EIP-712 sponsorships after its checks
(AgentRail sender, rate limits, cooldown after failed sponsored ops, per-op cost cap, paymaster pause, TOKEN-mode
allowance, and for agent ops the session-window mirror that refuses over-cap ops, T10). See ADR-031.

Context: `{ "mode": "sponsored" | "token", "sessionSigner": "0x..." }` (`sessionSigner` required for agent ops).
Config: `SPONSOR_*` environment variables (`src/sponsor/config.ts`); chains 31337 and 84532 only.

`src/e2e/phase3.ts` is the Phase 3 gate driver (`make e2e` locally, `make gate-phase3` on Base Sepolia).

**Phase 3b (next): own ERC-4337 v0.7 bundler** replacing Alto: mempool, ERC-7562 tracing, FailedOp decoding, batching,
replacement fees, reputation, metrics. Scope: `docs/PLAN.md`.
