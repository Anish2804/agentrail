# AgentRail Plan

Strict phase order. A phase is done when: implemented, tested, passing, committed, scorecard rows filled
(or explicitly "not yet measured"), report delivered, **and the reviewer says "go"**.
Legend: `[x]` done and evidenced, `[ ]` open.

## Phase 0: Foundation
- [x] Repo skeleton per brief section 3; MIT license; .gitignore covering secrets, build output and artifacts
- [x] CLAUDE.md, PLAN, DECISIONS (ADR-001..017), SCORECARD (generated), BENCHMARKS, BENCHMARK_PLAN, ENVIRONMENT
- [x] Toolchain pinned and installed (Foundry 1.10.1, pnpm 12.29.0, uv 0.13.15, gitleaks 8.30.1)
- [x] Contracts: foundry.toml (local/ci/coverage profiles), pinned submodules, toolchain sanity test
- [x] TS workspace (strict, typescript-eslint strictTypeChecked, Vitest) with real `parseUnits/formatUnits` + tests
- [x] Python uv workspace (ruff, mypy strict, pytest+hypothesis) with real integer money helpers + tests
- [x] Docker Compose lite profile (anvil osaka, postgres, redis): healthchecks, limits, unique ports/names
- [x] `make up` waits for health and runs a smoke test (chain id, P-256 valid and tampered vectors, postgres extensions, redis round-trip)
- [x] DESIGN_SYSTEM.md + tokens.json -> generated tokens.css + Tailwind v4 bridge; WCAG contrast gate (46/46)
- [x] CI: contracts, services, web, e2e (lite stack from a fresh clone), security (gitleaks, pnpm audit, pip-audit); SHA-pinned actions; Dependabot
- [x] Scorecard generator that rejects values without provenance
**Gate:** fresh clone -> `make up` works (lite). Verified locally; e2e workflow runs it on a clean CI runner.

## Phase 1: Smart account core (done, see ADR-016, 018-025)
- [x] Re-read ERC-4337 v0.7 (PackedUserOperation, validationData), ERC-7579, ERC-1271, ERC-165, ERC-7201, ERC-7562, WebAuthn L3
- [x] `AgentAccount`: validateUserOp, 7579 execute (single/batch x default/try; delegatecall disabled), executeFromExecutor, install/uninstall/isModuleInstalled,
      accountId, supportsExecutionMode/supportsModule, ERC-1271 with validator routing (first 20 bytes), global hook, pause check, admin isolation (ADR-018)
- [x] `AgentAccountFactory`: CREATE2 ERC-1967 proxies, getAddress, initCode, init-data validation, owner-bound salt, stake management
- [x] `PasskeyValidator`: authData flags (UP, optional UV), clientDataJSON type/challenge, low-s, precompile + fallback (ADR-016), replay-safe 1271 (ADR-021)
- [x] `MockUSDC` (EIP-3009 incl. bytes/1271 variant, 6 decimals)
- [x] Tests: unit for every function and revert; real WebAuthn test vectors; fuzz for malformed/high-s sigs; admin-isolation invariant; Slither in CI; gas snapshot; coverage gate
**Gate (met):** a passkey UserOp deploys an account and pays USDC on Anvil through EntryPoint v0.7 (`make e2e`, also in CI); passkey path tested with real Safari/Chrome vectors + 100 fixture cases; coverage and gas rows filled.

## Phase 2: Guardrails (FIRST MAJOR MILESTONE, on-chain part) (done, see ADR-010, 026-029)
- [x] `SessionKeyValidator` (ADR-008/009/026): validity window, maxPerTx, dailyLimit, maxTxPerDay, allowlists (recipients, target+selector),
      requireOwnerAbove (= maxPerTx), revoke; enforced in validateUserOp, in the execution guard, and in ERC-1271 (opt-in, ADR-027)
- [x] `SpendGuardHook`: rolling 24h net-outflow cap per asset, account-wide (ADR-028); kill switch stays in core (ADR-019), owner-only unpause
- [x] Verify ADR-010 (USDC bytes variant) on Base Sepolia (eth_call + state override, read-only)
- [x] Invariants: rolling outflow <= cap (session and account); paused / revoked / expired moves nothing; never pays a non-allowlisted
      recipient; only owner validator changes modules/policy (Phase 1 invariant updated to the executeUserOp path)
- [x] Carried to Phase 4: ERC-1271 daily budget (bounded nonces, ADR-027) -> done in Phase 4 (ADR-036)
**Gate (met):** on Anvil (`make e2e`, also in CI) an authorized session-key USDC payment succeeds; wrong recipient, over per-tx cap,
over daily cap, after revoke and after pause are refused on-chain with the intended reason; fuzz and invariants green.

## Phase 3: Gasless
- [x] `AgentPaymaster` (sponsored + USDC modes, postOp gas floor, validity window, stake/deposit) (ADR-030)
- [x] 3a: existing bundler (Alto v1.2.8, pinned) in Docker; canonical EntryPoint on Anvil (ADR-032)
- [x] 3b: own v0.7 bundler (mempool, simulation, ERC-7562 tracing, FailedOp decoding, handleOps batching, replacement
      fees, rate limit, reputation, metrics) on local Anvil (ADR-034/035). Base Sepolia support (L1 data fee in
      preVerificationGas, tracing RPC) and persistence: later.
- [x] SDK basics (counterfactual address, 7579 encoding, UserOp builder, passkey helper, session-key calldata, paymaster
      data + EIP-712 sponsorship; generated ABIs, cross-checked hash vectors) (ADR-033)
- [x] Sponsor RPC (ERC-7677) with rate limits and the T10 session-window mirror (ADR-031)
**Gate:** gasless deploy + session-key userOp on Base Sepolia (real hashes recorded).
- [x] local half: `make e2e` (Anvil + Alto + sponsor), all six steps, real hashes in `e2e-out/phase3-31337.json`
- [x] Base Sepolia half: `make gate-phase3`, all six steps on 2026-12-14 -> `docs/evidence/phase3-base-sepolia.json`

## Phase 4: x402
- [x] Re-read x402 v2 spec at the pinned commit (ADR-007); facilitator /supported /verify /settle /health /payments/{id} (ADR-037)
- [x] Replay lock, nonce lock, idempotent settle, reconciler, payment state machine, Postgres + Alembic, Redis pub/sub
- [x] ERC-1271 daily budget via bounded ERC-3009 nonces (ADR-036)
- [x] FastAPI middleware `require_x402_payment`; demo paid API; CLI signer (`python -m agentrail_shared.x402.cli`)
- [x] SDK `createX402Fetch` + `chainReader` (slot picking, maxAmount guard; vectors shared with forge / pytest)
- [x] `permit2` end to end: canonical Permit2 + `x402ExactPermit2Proxy` on Anvil from vendored code; EOA payers (ADR-037)
- [x] Facilitator + API as compose services (`make up-x402`, profile x402, ADR-038)
- [x] Gate on Base Sepolia (Circle USDC): `make gate-phase4`, 22/22 on 2026-12-15 -> `docs/evidence/phase4-base-sepolia.json`
**Gate:** 402 flow you can drive with curl settles on-chain; replay, expiry, wrong-amount and race tests pass; 0 double settlements under concurrency.
- [x] local: `make e2e-x402` (scripts/e2e-phase4.sh) on Anvil, all 22 checks: eip3009 (smart account, session key), SDK and
      permit2 (EOA, canonical proxy) payments; 28 + 2 settlements, Transfer logs and rows agree, 0 duplicate nonces
      -> `e2e-out/phase4-31337.json`

## Phase 5: Agents (then MVP CUT)
- [x] Runtime loop, mandate, signer (session key only, encrypted at rest), x402 transport, telemetry, budget planner, approvals (5a, ADR-039; `make e2e-agent` 5/5 on Anvil 2026-12-15)
- [x] Reconcile *unknown* ledger entries from `authorizationState`; run the agent as a service (`agentrail-agent serve`, 5b)
- [x] Approvals over HTTP (5c, ADR-041: API `/v1/approvals`, operator token, bound to the payment's intent hash)
- [x] Owner-signed approvals (5d, ADR-042: mandate `approval_by: owner`, passkey signature verified by the account via ERC-1271)
- [x] Approvals in the console (browser passkey), basic UI (ADR-043; `make e2e-console` 13/13 on Anvil 2026-12-16, real WebAuthn in headless Chromium)
- [x] Research, Risk, Orchestrator agents; agent-to-agent payment (5b, ADR-040; `make e2e-agents` 7/7 on Anvil 2026-12-15)
- [x] Compute Buyer agent (needs the Phase 6 marketplace) (6b, ADR-045: `agentrail-agent compute`; LLM tool `run_inference`, profiles `compute` / `analyst`: ADR-046)
- [x] Red-team agent (≥100 cases) incl. 500 USDC drain, 6×2 vs 10 cap, post-revoke, post-kill-switch; prompt-injection suite; mock-LLM CI (`make redteam`: 108 cases, 33 on-chain rogue-agent + 75 runtime; both run in CI's forge and python jobs)
**Gate:** agent pays autonomously within policy; rogue attacks blocked on-chain; injection tests pass. Then a basic UI, tag `mvp-1`.

## Phase 6: Compute
- [x] `ComputeMarketplace` (register/stake/unstake cooldown, createJob escrow, EIP-712 receipts, finalize, reclaim, reputation) (6a, ADR-044: 100% coverage, solvency invariants)
- [x] Redis Streams scheduler, heartbeats, sandboxed workers (CPU ONNX deterministic default) (6b, ADR-045; `make e2e-compute` 12/12 on Anvil 2026-12-16 with the `run_inference` tool, ADR-046)
- [ ] vLLM / GPU switch (per-job containers: 9d, ADR-060)
**Gate:** job completes and escrow releases.

## Phase 7: Disputes
- [x] Bonded challenges, M-of-N verifier attestations, slashing split, false-challenge penalty (7a, ADR-047: in `ComputeMarketplace`, 100% coverage, solvency invariants with disputes)
- [x] CHEAT_MODE worker, verifier service, sampling challenger bot, worker defence, live gate (7b, ADR-048)
**Gate:** dishonest worker slashed live; false challenge penalized; solvency invariant green.
- [x] local: `make e2e-disputes` 13/13 on Anvil 2026-12-22 (also in CI); `make eval-disputes` for E3 / E4

## Phase 8: Console + indexer + live feed
- [x] 8a: reorg-safe indexer, read API and live event stream (ADR-050); `make e2e-indexer` 14/14
- [x] 8b: console app shell and component library with `/design-system`; accounts, activity, jobs and providers from the indexer;
      live feed; x402 payment stream (ADR-051); `make e2e-console-data` 20/20, axe in CI
- [x] 8c: onboarding, policy editor, kill switch, command palette (ADR-052); `make e2e-console-owner` 18/18, in CI
- [x] 8d: attack arena, compute theater, guided demo (ADR-053); `make e2e-console-demo` 14/14, in CI
- [x] 8e: budgets in CI (ADR-054): script and style size per route, design system pictures (`make budgets`), Lighthouse at the end of the 8d gate
**Gate:** full demo from the UI with real data, within performance budgets.

## Phase 9: Hardening
- [x] 9a: owner recovery with guardians and a delay (`RecoveryExecutor`, ADR-055)
- [x] 9b: chaos suite (RPC / Redis / Postgres down, facilitator and worker killed, stalled chain, reorg) with recovery times
      (`make chaos`, ADR-056, in CI); runbooks (docs/RUNBOOKS.md)
- [x] 9c: mutation testing of the guardrail contracts (`make mutation`, in CI) and k6 load scripts (`make load`), ADR-057
- Aderyn was planned in 9c and is dropped: its maintainers have retired it (user decision, 2026-12-23)
- [x] 9d: open hardening items
  - [x] sponsor limits, bundler queue and reputation survive a restart (ADR-058)
  - [x] script integrity of the console: nonce policy, `make console-verify` (ADR-059)
  - [x] one container per compute job (ADR-060; gVisor selectable, not tested)
  - [x] THREAT_MODEL complete, its evidence checked by a test (ADR-061)
**Gate:** CI green; failure scenarios documented and passing.

## Phase 10: Release
- [x] 10a: release tooling (`make deploy` simulates first, `make check-deployment`), README "By the numbers" from CI, demo script,
      first FINAL_REVIEW.md (ADR-062)
- [x] 10b: Base Sepolia
  - [x] current contracts and a marketplace deployed and equal to the source (2026-12-24, docs/evidence/phase10-base-sepolia-deployment.json)
  - [x] Phase 3 (6/6) and Phase 4 (22/22) gates on that deployment (2026-12-24)
  - [x] two verifiers registered on the marketplace (2026-12-24; same operator, services not hosted yet)
  - [x] source of all eight contracts verified on Basescan (2026-12-24)
- [x] 10c: hosting
  - [x] gateway: one door, key for the console's server, size and rate limits (ADR-063, `make e2e-gateway`)
  - [x] services as one production Compose project, checked against Base Sepolia (ADR-064, `make gate-hosting`)
  - [x] free hosting prepared: `scripts/hosting.sh`, console settings and build for Vercel, client addresses behind TLS (ADR-065)
  - [x] public: Tailscale Funnel (TLS), console at https://agentrail-console.vercel.app, first account and first agent payment made there (2026-12-24)
  - [x] compute worker, verifiers and challenger: run on the laptop (ADR-066), provider registered (2026-12-24); first job bought there by an agent the same day
  - [x] alerts: a free outside monitor of the console's index status (docs/RUNBOOKS.md, 2026-12-24); payment and compute services not covered
- [x] 10d: final FINAL_REVIEW.md (2026-12-24). Latency and load numbers stay "not yet measured": there is no budget for a benchmark machine
**Gate:** brief section 10.6.F checklist all true with evidence.

## Required automated E2E scenarios (tracked from Phase 2 on)
create + deploy account · agent + restricted session key · authorized payment · over-limit rejected · 402 end to end ·
compute job escrow settled · revoke then payment fails · malicious worker slashed · duplicate payment no double-settle ·
facilitator outage -> safe pending, no double charge · kill switch invalidates on-chain ops and off-chain x402 signatures
