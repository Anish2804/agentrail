# CLAUDE.md: AgentRail engineering guide

Read this first in every session. Keep it current: update it at the end of every phase.

## What this is

AgentRail is open-source, non-custodial infrastructure for autonomous AI agents. Agents hold funds in
ERC-4337 v0.7 / ERC-7579 modular smart accounts under on-chain guardrails (session keys, spend caps,
allowlists, kill switch). They pay per call over HTTP with x402 (ERC-3009 / Permit2) and buy inference
from a staked compute marketplace with escrow, signed receipts, spot checks and attested slashing.
**Testnet only (Base Sepolia, chain 84532) and local Anvil. Never mainnet.**

## Current status

| Phase | Status |
|---|---|
| 0 Foundation | **done**, tag `phase-0-complete` (PR #1) |
| 1 Smart account core | **done**, tag `phase-1-complete` |
| 2 Guardrails (first milestone) | **done**, tag `phase-2-complete` |
| 3 Gasless (paymaster + bundler) | **done**, tag `phase-3-complete` (3a #11: paymaster, sponsor RPC, SDK, Base Sepolia gate; 3b #12: own ERC-7562 bundler) |
| 4 x402 | **done**, tag `phase-4-complete` (#13): local `make e2e-x402` and Base Sepolia `make gate-phase4` 22/22 on 2026-12-15 |
| 5 Agents | **done for MVP 1**, tag `mvp-1`: 5a runtime + red team (#14), 5b agent-to-agent, risk, reconciliation (#15), 5c approvals over HTTP (#16), D2 (#17), 5d owner-signed approvals (#18, `make e2e-agent` 9/9), console approvals (#20, `make e2e-console` 14/14); the Compute Buyer agent landed in 6b |
| 6 Compute | **in progress**: 6a `ComputeMarketplace` (#21, ADR-044); 6b worker + Redis Streams scheduler + sandboxed ONNX + Compute Buyer (#22, ADR-045); LLM `run_inference` tool (#23, ADR-046, `make e2e-compute` 12/12); open: vLLM / GPU switch |
| 7 Disputes | **done**, tag `phase-7-complete`: 7a bonded challenges, M-of-N verifier attestations, slashing (#35, ADR-047); 7b verifier, challenger bot, CHEAT_MODE worker, worker defence (#36, ADR-048, `make e2e-disputes` 13/13) |
| 8 Console + indexer | **done**, tag `phase-8-complete`: 8a reorg-safe indexer, read API, live stream (ADR-050, `make e2e-indexer` 14/14); 8b console shell, data pages, live feed (ADR-051, `make e2e-console-data` 20/20); 8c onboarding, policy editor, kill switch, command palette (ADR-052, `make e2e-console-owner` 18/18); 8d attack arena, compute theater, guided demo (ADR-053, `make e2e-console-demo` 14/14); 8e budgets in CI (ADR-054, `make budgets`); scorecard F5-F7 still need the benchmark machine |
| 9 Hardening | **done**, tag `phase-9-complete` (#42-#48): 9a owner recovery (ADR-055); 9b chaos suite + runbooks (ADR-056, `make chaos` 17/17, docs/RUNBOOKS.md); 9c mutation testing + k6 load scripts (ADR-057; Aderyn dropped); 9d: sponsor limits and bundler queue survive restarts (ADR-058); console script policy and verifier (ADR-059); one container per compute job (ADR-060); THREAT_MODEL complete (ADR-061) |
| 10 Release | **in progress**: 10a release tooling, README numbers, demo script, first review (ADR-062); 10b **done**, tag `phase-10b-complete`: Base Sepolia deployment of 2026-12-24, Phase 3 and 4 gates, source on Basescan, two verifiers registered (keys in `.env`, services not hosted); 10c in progress: gateway, hosted services (ADR-063, 064), free hosting (ADR-065); open: going public, 10d benchmark numbers (no budget) |

## Architecture (short)

```
Owner passkey (WebAuthn P-256) -> AgentAccount (4337 v0.7 + 7579 + 1271)
   validators: PasskeyValidator (owner), SessionKeyPolicyValidator (agents)
   hook: SpendGuardHook (rolling cap + kill switch); executor: RecoveryExecutor
Agent runtime (Python, session key only) -> bundler -> EntryPoint v0.7 -> AgentPaymaster
x402: resource server 402 -> agent mandate check -> session-key signature (validated via 1271)
      -> facilitator /verify + /settle -> USDC on Base Sepolia
Compute: ComputeMarketplace + Redis Streams scheduler + sandboxed workers + challenger
Console: Next.js + viem/wagmi; indexer: chain events -> Postgres (reorg-safe)
```
Full design: ARCHITECTURE.md. Decisions: docs/DECISIONS.md.

## Pinned versions (verified 2026-12-13; change only with an ADR)

| Area | Pin |
|---|---|
| Foundry | v1.10.1 (forge/anvil/cast) |
| solc / EVM | 0.8.28, via_ir, evm_version cancun |
| OpenZeppelin | v5.7.0 (`cab19933`) |
| account-abstraction | v0.7.0 (`7af70c89`) |
| Solady | v0.1.27 (`ca783f24`) |
| forge-std | v1.11.0 (`8e40513d`) |
| Node / pnpm / TypeScript | 22.22.1 / 12.29.0 / 6.0.3 (see ADR-006) |
| viem / wagmi / Next.js / React / Tailwind | 2.58.13 / 3.7.12 / 16.5.1 / 19.3.1 / 4.3.5 (installed in their phases) |
| Python / uv | 3.13 / 0.13.15 |
| Images (ADR-049) | ghcr.io/foundry-rs/foundry:v1.11.0, postgres:17.12-alpine, redis:8.12.2-alpine, node:26.15.0-alpine |
| x402 spec | coinbase/x402 @ `0e6e8c55` (v2 spec) |

## Addresses (verified on-chain on Base Sepolia, 2026-12-13)

| Contract | Address | How verified |
|---|---|---|
| EntryPoint v0.7 | `0x0000000071727De22E5E9d8BAf0edAc6f37da032` | eth_getCode: 16,035 bytes |
| Permit2 | `0x000000000022D473030F116dDEE9F6B43aC78BA3` | eth_getCode: 9,152 bytes |
| USDC (Circle) | `0x036CbD53842c5426634e7929541eC2318f3dCF7e` | x402 spec example + `version()` = "2" |
| P256VERIFY precompile | `0x0000000000000000000000000000000000000100` | RIP-7212 vector returns 1 |

Never invent addresses or ABIs. Anything unverified is recorded as an assumption in DECISIONS.md.

## Ports and names (unique to this project)

Compose project `agentrail`; containers `agentrail-*`; volumes `agentrail-*`.
anvil **18545**, postgres **15433**, redis **16380**, bundler (Alto) **14337**, sponsor RPC **14338**
(gate run on Base Sepolia: 14347 / 14348), api **18000**, facilitator **18402**, selling agent **18010**, compute worker **18020** (cheater in the gate 18021), verifiers **18030-18032**, challenger **18040**, indexer **18050** (gates: 18051 / 18052 and a private Anvil on 18546), console (web) **13000** (8b gate: 13002; 8c gate: 13003-13005, indexer 18053; 8d gate: 13006-13007, indexer 18054; budgets 13008-13009; script gate 13010-13013, `console-verify` 13011), demo buyer **18060**; chaos suite: proxies 18541-18543, facilitator 18403, api 18011, worker 18022, indexer 18055, Redis DB 11; load test: facilitator 18404, api 18012, indexer 18056, Redis DB 10. Reserved for later:
prometheus 19090, grafana 13001. Sibling projects on this machine use
5433/6380/9092: never touch their containers or volumes.

## Commands

```bash
make help            # all targets
make bootstrap       # submodules + pnpm install + uv sync (pinned lockfiles)
make up              # LITE stack (anvil+postgres+redis), waits for health, runs smoke test
make smoke           # chain id, P-256 precompile (valid + tampered vector), postgres ext, redis
make down | nuke     # stop | stop and delete agentrail volumes
make test            # forge (local profile) + vitest + pytest
make test-contracts-ci   # full-depth fuzz/invariant profile (CI-sized; heavy)
make coverage        # forge coverage + gate (core >= 95% lines/branches)
make gas             # gas snapshots: P-256 paths (gas_{solidity,precompile}.json), guardrails.json, paymaster.json
make slither         # static analysis, fails on medium+ (needs `uv tool install slither-analyzer==0.11.6`)
make up-gasless      # Phase 3 on top of `make up`: canonical EntryPoint (vendored code), deploy, AgentRail bundler + sponsor
make e2e             # Phase 1+2+3 gates on the local stack (needs `make up` + `make up-gasless`)
make up-x402         # Phase 4 on top of `make up`: facilitator + paid API as compose services (image infra/python)
make e2e-x402        # Phase 4 gate (needs only `make up`; starts the x402 services itself), curl-driven 402 scenarios
make gate-phase3     # Phase 3 gate on Base Sepolia (needs `make up` for Redis; funded testnet keys in .env; report -> docs/evidence/)
make gate-phase4     # Phase 4 gate on Base Sepolia (needs `make up` for Postgres/Redis; report -> docs/evidence/)
make e2e-agent       # Phase 5a/5c/5d gate (needs `make up`): agent pays within its mandate; operator and owner approvals
make e2e-agents      # Phase 5b gate (needs `make up`): orchestrator hires the research agent over x402, two accounts
make console-up      # console demo (needs `make up`): fresh account, x402 services, agent with owner approvals
make console         # console dev server on http://localhost:13000 (console-owner X= Y= CRED=, console-request)
make e2e-console     # console gate (needs `make up`): real browser passkey approves/denies, checked on-chain
make e2e-compute     # Phase 6b gate (needs `make up` + `make up-gasless`): agent buys a job (CLI and run_inference tool), escrow released
make e2e-disputes    # Phase 7b gate (needs `make up` + `make up-gasless`): cheating worker slashed live, false challenge penalized
make up-indexer      # Phase 8 (needs `make up` + `make up-gasless`): indexer on :18050; MARKETPLACES="0x.." to choose
make e2e-indexer     # Phase 8a gate (needs the same): index equals the contracts through real reorgs (private Anvil fork)
make e2e-console-data # Phase 8b gate (needs the same + `make browser`): pages equal the contracts, reorg, outage, axe
make e2e-console-owner # Phase 8c gate (needs the same): browser passkey creates an account, edits limits, pauses; agent pays or is refused
make demo-up        # whole console demo (needs `make up` + `make up-gasless`), then `make console` -> /demo; stop: make demo-down
make e2e-console-demo # Phase 8d gate (needs the same; no demo running): arena, kill switch, theater, guide from the UI
make budgets        # script/style size per route and design system pictures (UPDATE=--update after an intended change; look at them)
make sandbox-image   # image in which compute jobs run; the compute gates build it themselves
make e2e-sandbox     # Phase 9d: hostile code in a job's container (needs only Docker, ~30 s)
make e2e-gateway     # Phase 10c: hosted gateway: key, allowed paths, size and rate limits, live stream (needs only Docker, ~15 s)
make gate-hosting    # Phase 10c: production Compose project here against Base Sepolia, through its gateway (keys in .env, sends nothing, ~1 min)
make hosting-up      # Phase 10c: the hosted services on this machine, loopback only; hosting-open | hosting-close (public or not: ask the user first), hosting-status, hosting-down
make hosting-compute-up # Phase 10c: hosted worker, two verifiers, challenger as systemd user services (hosting-compute-down)
make gate-compute-hosting # Phase 10c: the same on a private fork of Base Sepolia (18547): job paid, cheater slashed; sends nothing (~80 s)
make e2e-console-scripts # Phase 9d: injected markup runs nothing, the verifier notices a changed server (no backend, ~20 s)
make console-verify URL=http://localhost:13000 # does this production console serve what this source tree builds?
make console-fund ACCOUNT=0x.. # 20 test USDC for an account made in the console (local Anvil)
make browser         # headless Chromium for the pinned playwright-core (again after every playwright-core bump)
make eval-disputes   # E3/E4: 400 real on-chain jobs (~1 min), cheat detection by sampling rate, false slashes
make eval-agent      # D2: agent task success rate with a mock LLM (60 seeded runs, no services); CI prints the report
make redteam         # Phase 5 red team, no services: on-chain rogue agent + runtime attacks; report -> e2e-out/redteam.json
make deploy          # Base Sepolia only (84532 checked): simulates; BROADCAST=1 sends (ask the user first); local deploys go through up-gasless
make check-deployment # is the code on Base Sepolia the code of this source tree? (reads only; RPC= DEP= for another chain)
make abis            # regenerate the SDK's abis.ts and the indexer's events.json (drift fails `make lint` and contracts-ci)
make simulations     # rebuild + verify the vendored EntryPointSimulations artifact (reproducibility check)
make lint | fmt      # all linters | auto-format
make tokens          # regenerate design-token CSS from docs/design/tokens.json
make scorecard       # regenerate docs/SCORECARD.md from docs/scorecard/metrics.json
make secrets         # gitleaks (history + working tree)
make chaos           # Phase 9b suite (needs `make up` + `make up-gasless`; ~1 min): outages, kills, stall, reorg; ONLY=rpc,reorg to pick
make mutation        # Phase 9c: mutants of the guardrail contracts (all: ~20 min, better in CI; ONLY=SpendGuard LINES=40-90 to pick)
make load            # Phase 9c: k6 on /verify and the read API (needs `make up` + `make up-gasless`; ~1 min, tiny rate, not a benchmark)
make bench           # fails loudly until its phase lands
```
Tools live in `~/.foundry/bin` and `~/.local/bin` (the Makefile adds both to PATH).

## Conventions

- **Branches:** `phase-N/topic` -> PR -> squash merge to `main`. Tag `phase-N-complete`. main stays green.
- **Commits:** conventional (`feat:`, `fix:`, `test:`, `docs:`, `chore:`, `ci:`, `perf:`); one logical change each.
- **Money:** integer base units only (USDC 6 decimals). `agentrail_shared.money` / `@agentrail/sdk` `parseUnits`.
- **Solidity:** ERC-7201 namespaced storage; custom errors; OZ / Solady audited primitives; no delegatecall
  execution mode unless an ADR justifies it.
- **Python:** ruff + mypy strict; Pydantic models at every boundary. **TS:** strict + typescript-eslint strictTypeChecked.
- **UI:** only design tokens (Tailwind theme resets default palettes); see docs/design/DESIGN_SYSTEM.md.
- **Secrets:** only Anvil keys in `.env.example`; real keys in gitignored `.env`; never log signatures or keys.
  Agents never see a raw private key, only scoped session keys. LLM output never becomes calldata directly.
- **Honesty rule:** no fake data, hashes, balances or confirmations anywhere. Metrics only from real runs,
  with env/date/command/samples. Dev-laptop numbers are never public.

## Environment rules (8 GB shared laptop)

Run `scripts/check-mem.sh` (done by `make up`) before heavy work; stop if < 1.5 GiB available. Never run two
heavy jobs at once. Local fuzz is short (256 runs / invariants 64x15); full depth runs in CI. Final
latency/throughput numbers come only from the benchmark machine (docs/BENCHMARK_PLAN.md). Details:
docs/ENVIRONMENT.md.

## Contracts layout and rules (Phase 1)

- `src/core/AgentAccount.sol` (UUPS proxy impl), `src/core/AgentAccountFactory.sol`, `src/modules/PasskeyValidator.sol`,
  `src/modules/SessionKeyValidator.sol`, `src/modules/SpendGuardHook.sol`, `src/libraries/{ExecuteCallLib,RollingWindow}.sol`, `src/mocks/MockUSDC.sol`.
- UserOp / 1271 signature = `validatorAddress (20 bytes) || validatorSignature`. Passkey signature = flat
  `abi.encode(r, s, challengeIndex, typeIndex, authenticatorData, clientDataJSON)` (OZ `WebAuthn.tryDecodeAuth`).
- Admin selectors validate only via the owner validator; executions may not target self, address(0) or modules (ADR-018).
  Module config goes through `configureModule` (ADR-020). Pause in core; setPaused/uninstall skip the hook (ADR-019).
- Forge tests run the Solidity P-256 fallback (cancun); `FOUNDRY_PROFILE=gas-osaka` and Anvil (osaka) use the precompile.
- Test fixture: `test/utils/AgentRailTest.sol` (`webauthnSign`, `ownerOp`, `handle`, `expectFailedOp`).
- Gas changes must be committed (`make gas`); CI diffs `snapshots/`. Slither triage: docs/security/slither-phase1.md.

- Session (agent) ops MUST be `executeUserOp.selector || execute(mode, data)`; session signature after the validator prefix =
  `signer(20) || ECDSA(EIP-191 over userOpHash)(65)`. 1271 session signature appends the ERC-3009 preimage (192 bytes) (ADR-026/027).
- Validation-phase storage is keyed `mapping(x => mapping(account => ...))` (account last) for ERC-7562 STO-021.
- Fixtures: `test/utils/GuardrailsTest.sol` (`pay`, `sessionOp`, `expectRejected`, `handleOk`). Phase 2 gate: `scripts/e2e-phase2.sh`.

## Phase 3 (gasless): layout and rules

- `src/paymaster/AgentPaymaster.sol` (OZ v5.7 `Paymaster`, MIT; never the GPL eth-infinitism BasePaymaster). Modes:
  SPONSORED (0) / TOKEN (1). paymasterData = `mode(1) | validUntil(6) | validAfter(6) | [tokenPerNative(32)] | sig(65)`.
  Sponsor signs EIP-712 `Sponsorship` over the whole op (ADR-030). TOKEN charge prices the v0.7 unused-gas penalty
  (10% of unused callGas + postOpGas, no threshold); never revert postOp on a failed refund (owedRefund).
- Fixture: `test/utils/PaymasterTest.sol` (`sponsored()`, `inToken()`, `sponsoredPay`, `sponsoredOwnerOp`, `approvePaymaster`,
  `submitExpectRevert`). Sponsor first, then account signature (it covers paymasterAndData).
- Sponsor RPC: `packages/bundler/src/sponsor` (ERC-7677). Agent ops need `context.sessionSigner` (T10 mirror, ADR-031).
- Local stack: `make up && make up-gasless`. Anvil gets EntryPoint v0.7 at the canonical address from
  `infra/anvil/entrypoint-v0.7.json`. Locally the AgentRail bundler (3b) runs; the Base Sepolia gate runs Alto (ADR-032).
- Deployments: `packages/contracts/deployments/<chainId>.json` (84532 committed, 31337 ignored).
- Base Sepolia (2026-12-14): testnet keys live only in `.env` (`scripts/testnet-keys.sh` generates them, prints addresses).
  Gate re-run: `make gate-phase3` (reuses the deployment). TOKEN mode with Circle USDC worked with the 60k postOp
  overhead; a dedicated postOp gas measurement is still open.
- SDK ABIs are generated (`make abis`); hash vectors in `test/vectors/sdk_hashes.json` are asserted by vitest and forge.

## Phase 3b (own bundler): layout and rules

- `packages/bundler/src/bundler`: `tracer.ts` (MIT JS tracer), `rules.ts` (ERC-7562, pure), `entrypoint.ts` (EntryPointSimulations
  via state override), `validation.ts`, `mempool.ts`, `reputation.ts`, `executor.ts` (bundling, FailedOp, fee-bump
  replacement), `lookup.ts` (receipts), `gas.ts`, `rpc.ts`, `main.ts`. Shared: `src/common/{jsonrpc,metrics,userop}.ts`.
- Safe mode is the default and needs `debug_traceCall` with JS tracers (Anvil has it). Chain 31337 only (ADR-034).
- OP-012 is enforced as GAS data flow (ADR-035): via-IR emits `GAS PUSH1 SWAP5 PUSH0 SWAP2 CALL` for our account's
  validator call. Strict bundlers may refuse it: check before any public-mempool use (Phase 9).
- Simulations artifact: `infra/bundler/entrypoint-simulations-v0.7.json`, reproducible with `make simulations`.
- viem clients in the bundler use `cacheTime: 0` (a cached block number hid just-mined bundles from receipt lookups).
- Rule-breaking test paymasters: `test/mocks/RuleBreakers.sol` (used by `make e2e` steps 7-8; never deploy elsewhere).

## Phase 4 (x402): layout and rules

- Python services (uv workspace): `services/x402-facilitator` (`agentrail_facilitator`: `schemes/exact.py` verify +
  settlement plan, `store.py` Postgres state machine, `sender.py`, `reconciler.py`, `events.py` pub/sub, `app.py`),
  `services/api` (`agentrail_api.x402.require_x402_payment` middleware + demo paid routes), shared wire models / codec /
  payer in `agentrail_shared.x402`. Migrations: `infra/migrations` (Alembic, `DATABASE_URL`, asyncpg).
- Payment id = keccak(chainId, token|Permit2, payer, nonce); `/settle` claims it with INSERT ON CONFLICT (ADR-037).
  The resource server always sends ITS requirements to the facilitator and holds a Redis replay lock per payment.
- Session 1271 signature now ends with `abi.encode(slot)`; the ERC-3009 nonce must be `x402Nonce(account, signer, day,
  slot)` and value <= `x402PerPaymentCap` (ADR-036). Vectors: `test/vectors/x402_vectors.json` (forge + pytest).
- Curl flow: `python -m agentrail_shared.x402.cli pay --required <PAYMENT-REQUIRED> ...` (key from `X402_SESSION_KEY`;
  `--method permit2` signs as an EOA with `X402_PAYER_KEY`).
- Permit2 + `x402ExactPermit2Proxy` run on Anvil from vendored code (`infra/anvil/x402-permit2.json`, installed by
  `scripts/anvil-canonical.sh`, also during `make up-gasless`). Permit2 payers are EOAs only (ADR-037); canonical
  addresses live in `agentrail_shared.x402.addresses`. The API offers permit2 only with `API_TRANSFER_METHODS`.
- Services: compose profile `x402` (`migrate`, `agentrail-facilitator` :18402, `agentrail-api` :18000), one image from
  `infra/python/Dockerfile` (ADR-038); `scripts/x402-up.sh` writes `infra/x402/local.env` (asset, payTo, methods), migrates
  and recreates them. Signer = Anvil #4 (`ANVIL_FACILITATOR_KEY`). The root `.dockerignore` is an allowlist: add new
  build inputs there. The gate calls x402-up.sh and saves service logs to `e2e-out/phase4-{facilitator,api}.log`.
- Gate notes: Foundry v1.10 `cast receipt ... status` prints `true`; `cast logs` needs `indexed` in the
  event signature and plain addresses as topics.
- Facilitator tests need the lite stack (Postgres `agentrail_test` DB, Redis); background jobs in scripts must be
  waited on by pid.

- Scenarios live in `scripts/lib/x402-scenarios.sh`, sourced by `e2e-phase4.sh` (Anvil) and `gate-phase4-base-sepolia.sh`.
  Postgres checks count only this run's rows (payer + token + created_at); log queries are chunked (`LOGS_CHUNK`, the
  public Base Sepolia RPC caps eth_getLogs at 200 blocks).
- Base Sepolia gate: merchant = sponsor address, facilitator signer = bundler utility key, permit2 payer = deployer;
  fresh account per run (0.1 test USDC, 0.0002 ETH deposit); `ACCOUNT_SALT=<n>` reuses a funded account whose setup op
  failed. Testnet forge scripts that call handleOps need `--gas-estimate-multiplier 300` (AA95 otherwise).
  Since Phase 10 `deployments/84532.json` has one `sessionValidator`; older files also had `sessionValidatorX402` (ADR-036).
- Facilitators of different chains may share Postgres/Redis: reconciler and locks are per network (ADR-037).
- SDK x402 lives in `packages/sdk/src/x402.ts` (tsconfig adds the DOM lib for fetch); `examples/x402-pay.mjs` is used by
  the gate.

## Phase 5 (agents): layout and rules

- `services/agent-runtime` (`agentrail_agent`): `mandate.py` (pure policy), `budget.py` (rolling ledger, task budget,
  planner), `signer.py` (keystore, `SessionSigner`), `chain.py`, `transport.py` (x402 pay flow), `approvals.py`,
  `telemetry.py`, `tools.py` (typed LLM tools), `model.py` (`ClaudeModel`, `ScriptedModel`), `loop.py`, `main.py` CLI.
- User decision (2026-12-16): no real-LLM runs (D3) for now; use `ScriptedModel` / the mock everywhere.
- LLM: `claude-opus-5-5` via `anthropic==2.21.0` Messages API, own tool loop (ADR-039); no sampling params, no forced
  tool_choice (400 on this model), `fallbacks="default"`. CI and red-team use `ScriptedModel` only; a real-LLM run
  spends money: ask the user first.
- The LLM never supplies amounts, payees, calldata or keys; tool results are untrusted data. A mandate may only be
  stricter than the on-chain session (startup check).
- Tests: `services/agent-runtime/tests` (`agent_testkit.py`: FakeChain + PaidApi that verifies payments like the chain).
  The Python image includes the runtime (add new workspace members to `infra/python/Dockerfile` and `.dockerignore`).
- CI e2e runs only the Phase 1-3 gate; `make e2e-x402` / `make e2e-agent` are local (follow-up: add to CI).
- 5b (ADR-040): `agents.py` (profiles `research` / `orchestrator`, `Peer`), `risk.py` (deterministic, refuse-only, mandate
  `risk` section), `seller.py` (`agentrail-agent serve`, reuses `agentrail_api.x402`; `job_budget <= price`),
  `transport.reconcile` (also `agentrail-agent reconcile` and at every start). Peers are hired by name only.
  The runtime now depends on the `agentrail-api` workspace package. `run` prints `refusals` (by mandate/risk/server).
- 5c (ADR-041): approvals over HTTP. `agentrail_api.approvals` (store + operator routes, mounted only with
  `API_OPERATOR_TOKEN`, >= 32 chars; `x402-up.sh` takes `X402_OPERATOR_TOKEN`); agents use `--approvals-redis`.
  The module has no `from __future__ import annotations` on purpose (FastAPI must resolve `Depends(operator)`).
- 5d (ADR-042): owner-signed approvals. Mandate `approval_by: "owner"`; `agentrail_api.approvals.OwnerSignatures` asks the
  account (`ownerValidator()` prefix + `isValidSignature`); SDK `ownerApprovalChallenge` / `ownerApprovalSignature`; test
  passkey `scripts/soft_passkey.py`; vectors from `ApprovalVectors.t.sol` (`WRITE_VECTORS=1`, copy to `test/vectors/`).
- Console (ADR-043): `apps/web` (Next.js App Router). Browser -> console routes only (`src/app/api/*`, guard in
  `src/server/guard.ts`: Host allowlist, Origin + JSON for POST, Sec-Fetch-Site); the operator token lives in
  `apps/web/.env.local` (written by `scripts/console.sh up`, gitignored). Approvals are always passkey-signed; the page
  recomputes `approvalIntentHash` before signing (`src/lib/approve.ts`). SDK: `webauthn.ts` (SPKI, DER). Strings in
  `src/lib/messages.ts`. The web app needs the SDK's dist (`pnpm --filter @agentrail/sdk build`). Gate driver:
  `apps/web/e2e/console.e2e.mjs` (playwright-core, CDP virtual authenticator; browser from `make browser`).
  `ConsoleOwner.s.sol` (Anvil only) rotates the demo owner to a browser passkey; forge scripts whose op gas limits are
  far above actual use need a big `--gas-estimate-multiplier` (1000 there) or handleOps fails AA95.
  Never run prettier over `apps/web/src/styles` (tokens.css is generated by `make tokens`).
- D2 (`tests/task_eval.py`): a heuristic mock LLM (retry once if nothing was paid, stop on refusal) over seeded
  scenarios; a run counts only with the expected outcome, exact ledger accounting and the invariants. It measures the
  runtime, not an LLM (that is D3). Mutations of the runtime or the mock make it fail; keep it that way.
- Red team: `test/redteam/RedTeam.t.sol` (`test_rt_onchain_*`, rogue agent with the raw key) and
  `tests/test_agent_redteam.py` (`CASES` catalog, `rt_*` ids; every case also runs the four invariants). Add a case
  to the catalog, not a new test function; keep >= 100 (`RT_MIN`). PaidApi only records `settled` on real settlement.

## Phase 6 (compute): layout and rules

- `src/compute/ComputeMarketplace.sol` (ADR-044): provider stake + signer key, EIP-712 `Quote` (buyer-bound, single use)
  and `Receipt` (jobId, modelId, inputHash, outputHash), escrow + locked collateral, `finalize` after the challenge
  window, `reclaim` after the deadline, credits paid by `claim()` to `msg.sender` only.
- Session-key buyers fund a job with ONE UserOp batching `USDC.transfer(marketplace, price)` + `createJob` (surplus
  funding); the marketplace must be an allowed recipient and `createJob` a call permission. Never split them.
- Fixture `test/utils/ComputeTest.sol`; invariants `test/invariant/ComputeSolvency.t.sol` (handler + reachability test:
  keep every path reachable when adding actions); gas `snapshots/compute.json`.
- Use OZ `ReentrancyGuard`, not the transient one (Slither 0.11.6 IR failure -> false "uninitialized state").
- External view calls inside `vm.expectRevert(...)` arguments are consumed as "the next call": compute signatures and
  digests before `expectRevert`. Memory structs alias (`Quote memory bad = q` is the same struct).
- 6b (ADR-045): `services/compute-worker` (`agentrail_worker`: `service.py` core, `queue.py` Redis Streams scheduler,
  `sandbox.py`, `tx.py` relayer, `jobs.py`, `app.py`, `main.py`; env `WORKER_*`). Signer key (quotes + receipts, no funds)
  is the provider's on-chain signer; the relayer key pays gas. Python clients: `agentrail_shared.compute` (digests,
  calldata, reads; vectors `test/vectors/compute_vectors.json` from `ComputeVectors.t.sol`, `WRITE_VECTORS=1`) and
  `agentrail_shared.userop` (v0.7 hash, session callData/signature, bundler client; SDK vector).
- Reference model `models/reference-mlp-1.onnx` is untrained (seeded) and pinned by sha256; rebuild check:
  `uv run python services/compute-worker/scripts/build_reference_model.py --check`. Changing the featurizer, the
  output format or ORT settings changes every outputHash: treat it like a contract change.
- Buyer: `agentrail_agent.compute` (`agentrail-agent compute`, ComputeMandate). Estimate session ops with a REAL session
  signature (a dummy under-measures validation) and 2x verification gas (AA26 at 1x on our bundler).
- Gate `scripts/e2e-phase6.sh` runs the worker from `.venv/bin/python` (a signal to `uv run` reached the script); traps
  under `set -e` need `|| true` after `wait`. Worker tests need the lite stack's Redis (DB 13); test kits live in
  `*_testkit.py` (one `conftest.py` name per mypy run).

- `run_inference` (ADR-046): the LLM names a provider and model of the compute mandate (enums in the tool schema) and
  gives only the input text; `max_price` can only lower the price. `ComputeBuyer.buy(..., price_cap=, task=)` charges the
  task budget like x402 (hold -> spend; unknown outcome stays spent). Profiles `compute` (no x402: `Toolbox(None, ...)`)
  and `analyst` (x402 + compute); `run --compute-mandate --bundler`. Payments in a run report include `compute_paid`.

## Phase 7 (disputes): layout and rules

- 7a (ADR-047) lives in `ComputeMarketplace`: `challenge` (bond = max(minChallengeBond, price * challengeBondBps), funded
  like a job), `resolveChallenge` (M verifier EIP-712 `Attestation(jobId, receiptOutputHash, outputHash)` signatures,
  verifiers strictly ascending, majority quorum `2 * M > verifierCount`, never the provider or its signer),
  `expireChallenge` (no verdict: bond back, receipt stands). Statuses appended: `Challenged` (5), `Slashed` (6).
- Dispute state is separate (`DisputeParams`, `challengeOf`, `slashCount`) so `Job`, `Provider` and `Params` keep their
  ABI; keep it that way (the worker, buyer and gate decode them). Splits are snapshotted at challenge time.
- Slash = the job's collateral only: challenger gets bond + `slashRewardBps`, protocol the rest, buyer refunded, provider
  deactivated. False challenge: provider gets `falseChallengeRewardBps` of the bond, protocol the rest, job finalizes.
- Fixture helpers: `challengeJob`, `attest`, `resolve`, `two()` (ComputeTest sorts its 3 verifier keys by address).
  Invariants add `invariant_slashCountMatchesJobs` and `test_handler_reachesEveryDisputePath`. Python:
  `agentrail_shared.compute.attestation_digest` (vector in `compute_vectors.json`).
- 7b (ADR-048): `services/compute-verifier` (`agentrail_verifier`: `verifier.py`, `challenger.py`, `store.py`; env
  `VERIFIER_*`, `CHALLENGER_*`), `agentrail_shared.disputes` (collect + check attestations, next settlement call),
  worker `cheat.py` and defence in `service.py` (`WORKER_VERIFIERS`), buyer `auditors` in the compute mandate.
- The challenger must never reveal whether a job is sampled before it is settled (`public_view`), and a failed re-run
  must never lead to a challenge.
- Marketplace funding order: unaccounted balance, then credit, then `transferFrom`. Never put credit first again: it
  strands the caller's transfer for the next caller.
- Dispute tests reuse `worker_testkit.py` (pytest `pythonpath`); its FakeMarketplace enforces the dispute rules. Anvil mines
  one block per second here: a script with many transactions should call `evm_mine` after each send (`dispute_eval.py`).
- CI steps that pipe into `tee` need `shell: bash` (pipefail), set as the workflow default in e2e and contracts-ci.

## Phase 8 (console, indexer): layout and rules

- 8a (ADR-050): `services/indexer` (`agentrail_indexer`: `chain.py` reads, `sources.py` what to index, `indexer.py` loop,
  `store.py`, `app.py` API + SSE, env `INDEXER_*`; `agentrail-indexer sources` writes `INDEXER_SOURCES` from a deployment).
- Events are the only stored state; read models are views (migration 0002). Never add a table that is updated in place:
  a rollback would not undo it. New view: keep `seq` order, and compare it with contract reads in `tests/live_gate.py`.
- New contract event: `make abis` (list in `scripts/sdk/abis.py` `INDEXED`); a changed ABI rebuilds the index by itself.
- Amounts leave the API as digit strings through `_units` (`str(Decimal)` prints 250000 as 2.5E+5).
- Balances and anything that decides about money come from the chain, not from the index.
- Tests: `indexer_testkit.py` FakeChain (real hashes, blooms, reorgs). Reorgs on the shared Anvil would break the bundler:
  use a private fork (`scripts/lib/private-chain.sh`, sourced by both Phase 8 gates). It overwrites `e2e-out/phase6-env.txt`.

- 8b (ADR-051): `apps/web/src/views/*` (one per page), `components/IndexProvider.tsx` (the only stream, chain clock),
  `useRead.ts` (re-reads when `feed.version` changes), `lib/feed.ts` (reducer), `lib/index-wire.ts` (strict parsers),
  `lib/describe.ts` (event sentences), `lib/jobs.ts` (steps, model names), `server/indexer.ts` (path allowlist: a new
  indexer read must be added there). New shared component: show every state on `/design-system`.
- Read-only routes use `readContext()` / `guardedRead` (no secret); `context()` is for routes that need the operator token.
- Streams only in visible tabs (6 HTTP/1.1 connections per host): a gate must not hold more than 4 visible pages at once.
- Never render a failed read as empty or zero: `Loaded` / `ErrorState`, `null` for an unreadable amount.
- Gate pair: `services/indexer/tests/console_scene.py` (acts, answers from contracts only) and `apps/web/e2e/data.e2e.mjs`.

- 8c (ADR-052): `lib/policy.ts` (the only encoder/decoder of owner changes, also the server's allowlist), `lib/ops.ts` (what the
  page checks before signing), `lib/review.ts` (words), `server/ops.ts` (price, relay, status), `components/OwnerAction.tsx`
  (the only place that signs a change), views `StartView`, `PolicyView`. A new owner change: add it to `Change`, `encodeChange`,
  `parseChange`, `reviewChange` and `owner.test.ts`.
- Say it whenever a limit is shown: x402 payments are outside the account-wide cap and have their own per-key budget.
- ADR-067: "May buy compute jobs" is one box = marketplace payee + `createJob` (`buysCompute`, `parseGrant`); never grant one half. The marketplace is
  `marketplace` in the deployment JSON; `up-gasless` writes none, the 8c gate deploys one.
- 8d (ADR-053): `lib/attacks.ts` (attempts, verdicts), `lib/theater.ts` (actors and money from job events), `server/demo.ts` (Anvil only,
  `demoRoute`), `scripts/demo.sh`, `scripts/demo_buyer.py`. A new attack: add it to `ATTACKS`, `calls` and `messages.arena.attacks`.
  The dispute stack is shared with the Phase 7 gate (`scripts/lib/dispute-stack.sh`), the browser gates' setup is `scripts/lib/gate-console.sh`.
- `next build` typechecks `test/` too: don't edit `apps/web` while a console gate builds.
- 8e (ADR-054): the start page has ~1 KB of script budget left, and builds vary by ~0.4 KB. What every page loads (`AppShell`, `IndexProvider`, `lib/parse.ts`,
  `lib/index-wire.ts`, `lib/messages.ts`) must not import viem hashing or page-only texts: those go to `lib/messages-pages.ts`.
- After `make coverage`, restore `packages/contracts/snapshots/` (it rewrites them and CI's gas job then fails).

## Phase 9 (hardening): layout and rules

- 9a (ADR-055): `src/modules/RecoveryExecutor.sol`, `AgentAccount.recoverOwner`. The recovery module is an immutable of the account
  implementation: deploy it before the factory (4th constructor argument is the factory owner, 3rd the recovery module). Never let another executor
  reach `recoverOwner`, and never give it more effects. Account id is 0.3.0; the sponsor also accepts 0.2.0 (Base Sepolia).
- 9b (ADR-056): `scripts/chaos.py` (`Proxy`, `Suite`, one method per fault, `audit`), `scripts/chaos.sh`. New fault: add it to `Suite.scenarios`; the audit
  must keep comparing independent books. It overwrites `e2e-out/phase{4,6}-env.txt`.
- Never mark a payment `failed` while a transaction of it may still land, and never release an agent's reservation on an undecided answer.
- Infrastructure errors (`service.OUTAGE`) must not count against a job. Redis test DBs in use: 9-15; take a free one for a new suite.
- 9c (ADR-057): a surviving mutant needs a test; only a change without any effect goes into `docs/security/mutation-equivalent.json`, with its reason.
  New guardrail tests must be in `TESTS` of `scripts/mutation.py` to count, and may not depend on the bytecode.
- 9d (ADR-058): sponsor state changes only through `SponsorStore.update` (lock, decide, record, then sign); limits are pure functions in
  `sponsor/policy.ts`. Bundler: `Persistence.accept` before `mempool.add`; only an `RpcError` is a verdict about an op, any other error keeps it.
  Both need Redis (`SPONSOR_REDIS_URL`, `BUNDLER_REDIS_URL`); vitest uses DB 9, the restart gate its own Redis on 16381 and sponsors on 14358 / 14359.
- 9d (ADR-059): every page needs the nonce of `src/proxy.ts`; an inline `<script>` must carry it (see `layout.tsx`), and nothing may load from
  another address. Keep pages free of per-request content, or `e2e/verify.mjs` cannot compare them. `next dev` writes `apps/web/AGENTS.md`: don't commit it.
- 9d (ADR-060): models run only through `container.open_sandbox` (settings `*_SANDBOX`, `*_SANDBOX_IMAGE`, `*_SANDBOX_RUNTIME`). After a change of
  `agentrail_worker` a service refuses the old image: `make sandbox-image`. Import onnxruntime only in `sandbox.infer`, which switches its telemetry off.
- 9d (ADR-061): a new threat is a row in THREAT_MODEL.md; its evidence must name an existing test, file or make target
  (`scripts/tests/test_threat_model.py`), so rename both together. Redis records about a job id hold only
  while the chain agrees: a reorg or a new Anvil can give the id to another job.
- Laptop and CI numbers of `make load` and `make chaos` are not scorecard values: latency and recovery times come from the benchmark machine.

## Phase 10 (release): layout and rules

- 10c (ADR-063): `infra/gateway` is the only door to hosted services: a new public path is a new `location` there and a case in
  `scripts/gateway_gate.py`. The console sends its key with `gatewayHeaders(url)` (`apps/web/src/server/gateway.ts`), only to the gateway's
  own address: use it for every new call to a service.
- 10c (ADR-064): `infra/hosting/compose.yml` (project `agentrail-host`, gateway on 18080; the gate runs as `agentrail-hostgate` on 18081),
  settings from `scripts/hosting-env.sh`. A secret goes in as an environment variable of the one service that needs it, never on a command
  line; add it to `secrets` in `scripts/gate-hosting.sh`, which searches all logs for them.
- 10c (ADR-065): zero budget (user decision, 2026-12-24): services on this laptop behind Tailscale Funnel, console on Vercel Hobby
  (`apps/web/vercel.json`), online only while the laptop is. Never propose anything that costs money. `scripts/hosting.sh`; the console's
  settings go to Vercel with its `console` command. `AGENTRAIL_DEPLOYMENT` may hold the deployment JSON itself.
- The compute buyer reaches a bundler behind the gateway with `AGENT_BUNDLER_KEY`. After `createJob` every service may be a block behind:
  a paid job is asked for again (`_post_job`, `_visible_s`), never dropped on the first 404. It pays its own gas (no sponsor yet).
- 10c (ADR-066): `scripts/hosting-compute.sh`: ports 18120, 18130, 18131, 18140, Redis 18190 (gate: 182xx, 18191), code and settings copied to
  `~/.local/share/agentrail-host` by `install`: run it again after a change. `register` prints a plan; `BROADCAST=1` sends it: ask the user first.

## Phase 5 entry notes

- Agents pay x402 with `createX402Fetch` (TS) or `agentrail_shared.x402.payer` (Python): smart accounts use
  `eip3009` with a session slot per payment; permit2 is for EOAs only (ADR-037).
- Own bundler on Base Sepolia (OP-stack L1 data fee in preVerificationGas, tracing RPC) and mempool persistence are open.
- `make secrets`: history scan uses `.gitleaks.toml` (same as CI); the working-tree scan uses `.gitleaks-dir.toml`, which
  extends it and skips only gitignored local files: `.env`, `infra/x402/local.env` (user decision, 2026-12-16), `infra/hosting/.env`
  (user decision, 2026-12-24) and the console's local files.
