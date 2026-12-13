# Threat Model (STRIDE)

Status: **skeleton**. Each threat gets a mitigation plus a test, or a documented residual risk, as components land (completed in Phase 9).

| # | Threat | STRIDE | Planned mitigation | Test / evidence | Phase |
|---|---|---|---|---|---|
| T1 | Compromised agent / prompt injection drains funds | T, E | **Phase 2 on-chain part done:** session key may only pay allowlisted recipients, <= maxPerTx per op, <= dailyLimit and <= maxTxPerDay per rolling 24h, allowlisted (target, selector) calls, no native value, no admin; account-wide SpendGuardHook cap. Mandate + typed builders in Phase 5 | `GuardrailsInvariant` (ghost ledger), SessionKeyValidator unit + fuzz, `make e2e` Phase 2 gate | 2, 5 |
| T2 | Stolen session key | S, E | **Phase 2 done:** expiry via validationData, caps, revoke (also blocks already-validated ops in the same bundle), kill switch blocks validation, execution and ERC-1271 | revoke/pause unit tests, invariant, Anvil gate | 2 |
| T3 | Malicious API (payTo/amount swap) | T | exact match of payTo/amount/asset/network; allowlist in code and on-chain | x402 tests | 4, 5 |
| T4 | Replay of payment authorization | R, T | ERC-3009 nonce, Redis SET NX lock, domain/chain binding, ERC-7739-style account binding | replay tests | 4 |
| T5 | Duplicate settlement | T | idempotent settle, unique constraints, reconciler | 10k concurrency test | 4 |
| T6 | Module-install attack | E | **Phase 1 done:** admin selectors validate only via the owner validator; executions cannot target self/0/modules; hook cannot block pause or its own removal (ADR-018/019) | `AdminIsolationInvariant` (real EntryPoint, non-owner validator that always signs), `testFuzz_nonOwner_onlyExecuteSelector`, unit tests | 1, 2 |
| T7 | Paymaster drain | D | signed sponsorship, validity window, off-chain rate limit, postOp floor | paymaster invariant | 3 |
| T8 | Malicious compute worker | T | stake, receipts, spot checks, attested slashing | cheat-worker demo | 6, 7 |
| T9 | RPC failure / reorg | D | settlement_pending + reconciler; reorg-safe indexer | chaos tests | 4, 8, 9 |
| T10 | Session key hits daily cap but ops still included (gas grief) | D | residual risk (ADR-008/026): measured 151,897 gas per refused op; paymaster refuses once its mirror shows the cap reached (Phase 3) | `GuardrailsGasTest`, paymaster test (Phase 3) | 2, 3 |
| T11 | Cross-account / cross-chain replay of an owner 1271 signature | S, R | replay-safe hash binds chainId, validator and account (ADR-021) | `PasskeyValidator.t.sol` replay-safe tests | 1 |
| T12 | Counterfactual address squatting with another owner | S | CREATE2 salt includes `keccak(ownerInitData)` (ADR-022) | factory tests | 1 |
| T13 | Signature malleability (high-s) / forged WebAuthn assertion | S | OZ P256 low-s; WebAuthn type/challenge/UP/UV/BE-BS checks; garbage signatures fail without reverting | 100 fixture cases, real browser vectors, fuzz | 1 |
| T14 | Malicious upgrade | E | UUPS upgrade only via owner validator (admin selector) (ADR-023) | AgentAccount upgrade tests, invariant (impl slot unchanged) | 1 |
| T15 | ERC-1271 (x402) session payments bypass the daily limit (static call cannot record spend) | T, E | per-authorization checks + `allow1271` opt-in now (ADR-027); bounded-nonce daily budget in Phase 4 | `test_1271_*`, Phase 4 tests | 2, 4 |
| T16 | Validator approves one execution, account performs another (calldata parsing mismatch) | T, E | one strict canonical decoder shared by account and validator; batch pre-validation (ADR-026) | `Libraries.t.sol` fuzz (canonical == ABI, junk never accepted non-canonically), corrupted-batch fuzz | 2 |
| T17 | Session revoked or validator uninstalled after validation, op executes anyway (same bundle) | E | execution guard re-checks session and window; account re-checks the validator is installed | `test_revokeInSameBundle_*`, `test_executeUserOp_validatorUninstalledBeforeExecution_reverts` | 2 |

