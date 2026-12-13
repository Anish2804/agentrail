# Threat Model (STRIDE)

Status: **skeleton**. Each threat gets a mitigation plus a test, or a documented residual risk, as components land (completed in Phase 9).

| # | Threat | STRIDE | Planned mitigation | Test / evidence | Phase |
|---|---|---|---|---|---|
| T1 | Compromised agent / prompt injection drains funds | T, E | session-key caps + allowlists on-chain; SpendGuard account cap; mandate; LLM never builds calldata | red-team suite, invariants | 2, 5 |
| T2 | Stolen session key | S, E | expiry, per-tx/daily caps, revoke, kill switch (also blocks 1271) | revoke/pause tests | 2 |
| T3 | Malicious API (payTo/amount swap) | T | exact match of payTo/amount/asset/network; allowlist in code and on-chain | x402 tests | 4, 5 |
| T4 | Replay of payment authorization | R, T | ERC-3009 nonce, Redis SET NX lock, domain/chain binding, ERC-7739-style account binding | replay tests | 4 |
| T5 | Duplicate settlement | T | idempotent settle, unique constraints, reconciler | 10k concurrency test | 4 |
| T6 | Module-install attack | E | only owner (passkey) validator can install/uninstall; invariant | invariant | 1, 2 |
| T7 | Paymaster drain | D | signed sponsorship, validity window, off-chain rate limit, postOp floor | paymaster invariant | 3 |
| T8 | Malicious compute worker | T | stake, receipts, spot checks, attested slashing | cheat-worker demo | 6, 7 |
| T9 | RPC failure / reorg | D | settlement_pending + reconciler; reorg-safe indexer | chaos tests | 4, 8, 9 |
| T10 | Session key hits daily cap but ops still included (gas grief) | D | paymaster refuses once local mirror shows cap reached; residual risk documented (ADR-008) | paymaster test | 2, 3 |
