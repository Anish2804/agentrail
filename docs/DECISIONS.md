# Architecture Decision Records

Format: context, decision, alternatives, trade-offs. Status: Accepted / Proposed / Superseded / Assumption.
Every unverified external fact is recorded here as an **Assumption** with how and when it gets verified.

---

## ADR-001: Polyglot monorepo (Foundry + pnpm + uv)
**Status:** Accepted (Phase 0)
**Context:** Contracts (Solidity), SDK/bundler/web (TypeScript) and services (Python) must version together;
the reviewer wants one repo that is easy to clone.
**Decision:** One repo with the structure from the brief, section 3. Foundry project in `packages/contracts` (libs as
git submodules pinned to tags), pnpm workspace for TS, uv workspace for Python. Root Makefile is the single entrypoint.
**Alternatives:** Turborepo/Nx (adds a tool with no current need); separate repos (more friction, worse cross-language changes).
**Trade-offs:** Three package managers; mitigated by `make bootstrap` and lockfiles (`pnpm-lock.yaml`, `uv.lock`).

## ADR-002: Stay on EntryPoint v0.7 although v0.8 and v0.9 exist
**Status:** Accepted (Phase 0)
**Context:** `eth-infinitism/account-abstraction` latest is v0.9.0 (2025-11-16). The brief specifies v0.7.
**Decision:** Pin tag `v0.7.0` (`7af70c89`). EntryPoint v0.7 is deployed on Base Sepolia at
`0x0000000071727De22E5E9d8BAf0edAc6f37da032` (eth_getCode: 16,035 bytes, checked 2026-12-13).
**Alternatives:** v0.8 (EIP-7702 support, ERC-712 userOpHash); v0.9.
**Trade-offs:** v0.7 has the broadest bundler/paymaster tooling support. We lose v0.8's 7702 support (not needed) and
its typed-data userOpHash. Migrating later means a new account implementation version, which the factory/proxy design allows.

## ADR-003: solc 0.8.28, via_ir, evm_version cancun
**Status:** Accepted (Phase 0)
**Context:** Latest 0.8.x is 0.8.39 and 0.9.0 exists. OZ 5.7 needs at least `^0.8.27` in some files; EntryPoint v0.7 `^0.8.23`.
**Decision:** Keep the brief's 0.8.28. Verified in Phase 0: the toolchain test compiles EntryPoint v0.7 and OZ 5.7 under via_ir.
`cancun` codegen is accepted by Base Sepolia; precompiles (P-256 at 0x100) are called by address, so the EVM target
does not limit them.
**Alternatives:** 0.8.39 (newer optimizer fixes); 0.9.0 (breaking changes, ecosystem lag).
**Trade-offs:** We miss later compiler fixes. Revisit if a known bug affecting our code is listed for 0.8.28.

## ADR-004: Local Anvil runs the `osaka` hardfork
**Status:** Accepted (Phase 0)
**Context:** PasskeyValidator should use the P-256 precompile when present. Probe on Anvil 1.10.1 with the RIP-7212 vector:
`cancun` and `prague` return empty (no precompile); `osaka` returns `1` (EIP-7951).
Base Sepolia also has it: the same vector returns `1` (checked via public RPC); Base Azul set the cost to 6,900 gas.
**Decision:** Compose runs `anvil --hardfork osaka`. `make smoke` asserts the precompile accepts the valid vector and rejects a tampered one.
The Solidity fallback is still implemented and tested (forced by test harness) and its gas is reported separately.
**Trade-offs:** Local chain is closer to Base than a plain cancun chain. Osaka-only opcodes must not leak into contracts
(enforced by compiling for cancun).

## ADR-005: Python 3.13 for services
**Status:** Accepted (Phase 0)
**Context:** Dev machine has 3.14; torch 2.15 / onnxruntime 1.32 wheels and slim images are most reliable on 3.13.
**Decision:** `requires-python = ">=3.13,<3.14"`, `.python-version = 3.13`; uv manages the interpreter.
**Trade-offs:** Not on the newest interpreter; upgrade when the ML wheel matrix is confirmed for 3.14.

## ADR-006: TypeScript 6.0.3, not 7.x
**Status:** Accepted (Phase 0)
**Context:** npm `latest` is TypeScript 7.0.2 (native Go compiler). `typescript-eslint@8.75.0` peer range is `>=4.8.4 <6.1.0`.
**Decision:** Pin TypeScript 6.0.3 so strict type-aware linting works.
**Alternatives:** TS 7 with no type-aware linting (rejected: lint strictness is a quality goal).
**Trade-offs:** Slower type checks than TS 7. Revisit when typescript-eslint supports 7.

## ADR-007: Follow x402 v2 wire format, pinned to a spec commit
**Status:** Accepted (Phase 0), details verified again at the start of Phase 4
**Context:** x402 v2 spec (coinbase/x402 @ `0e6e8c55`, 2026-10-15) read on 2026-12-13:
- HTTP headers: `PAYMENT-REQUIRED` (server -> client, base64 JSON `PaymentRequired`), `PAYMENT-SIGNATURE` (client -> server),
  `PAYMENT-RESPONSE` (settlement). v1 used `X-PAYMENT` / `X-PAYMENT-RESPONSE`.
- `x402Version: 2`; networks are CAIP-2 (`eip155:84532`).
- Facilitator: `POST /verify` (read-only, must not commit state), `POST /settle`, `GET /supported`.
- Schemes in spec: `exact`, `upto`, `batch-settlement`, `auth-capture`. `exact` on EVM uses
  `extra.assetTransferMethod` = `eip3009` (default) or `permit2` via `x402ExactPermit2Proxy` (witness pattern).
- v2 defines payment-flow orderings per transfer method (e.g. verify -> resource -> settle; `upfront`; `escrow`).
**Decision:** Implement exactly this wire format; build our own facilitator. Use the official `x402` Python (2.31.0) / `@x402/core`
(2.34.0) packages only as conformance oracles in tests.
**Trade-offs:** The spec is moving (repo is migrating toward an `x402-foundation` org). We pin a commit in docs/specs and re-read before Phase 4.

## ADR-008: ERC-7562 validation rules shape the session-key policy design
**Status:** Accepted (design constraint for Phases 1-2)
**Context:** Under ERC-7562, `validateUserOp` may not use `TIMESTAMP`/`NUMBER`, and may only access storage associated with
the sender account. Bundlers drop ops that break these rules.
**Decision:**
1. Time bounds (`validAfter`, `validUntil`, session expiry) are returned in packed `validationData`, never read from `block.timestamp` in validation.
2. Per-tx caps, allowlists (targets/selectors/tokens/recipients) and revocation are checked in validation, using storage keyed by `account`
   (`mapping(address account => ...)`), which counts as account-associated storage.
3. Rolling 24h windows (daily limit, maxTxPerDay) are enforced **during execution** (validator execution-phase hook and SpendGuardHook),
   where timestamp access is allowed. Exceeding them reverts the execution (the UserOp is included but its call fails and spends nothing).
**Trade-offs:** A session key that has hit its daily cap can still get ops included and pay gas for the failed call. Mitigations: the paymaster refuses
sponsorship off-chain once the local mirror shows the cap reached, and the agent mandate blocks before signing. Documented in THREAT_MODEL.md.

## ADR-009: ERC-1271 session signatures carry the typed-data preimage
**Status:** Accepted (design for Phases 2 and 4)
**Context:** USDC's `transferWithAuthorization` calls `isValidSignature(hash, sig)` on the smart account. A bare hash does not reveal amount or recipient,
so the policy could not be enforced.
**Decision:** The session-key signature blob encodes `validator || sessionKeySig || typedDataPreimage` (the TransferWithAuthorization or
Permit2 witness struct plus domain). The validator recomputes the EIP-712 digest from the preimage, requires it to equal `hash`, then enforces
token/recipient/amount/caps and session validity. Replay across accounts is prevented ERC-7739-style (the account address and chainId are bound
in the signed content). `isValidSignature` returns `0xffffffff` when the account is paused or the key is revoked or expired.
**Alternatives:** Allow any 1271 signature by a session key (rejected: lets a compromised key sign unlimited off-chain payments).
**Trade-offs:** Larger signatures (~400-600 bytes) and higher verification gas. Only `bytes`-signature token functions work (see ADR-010).

## ADR-010: Verified: Base Sepolia USDC supports the `bytes` signature variant (ERC-1271 signers)
**Status:** Verified on-chain (Phase 2, 2026-12-13). Was: assumption.
**Evidence (read-only, public RPC `https://sepolia.base.org`, chain id 84532):**
- USDC proxy `0x036CbD53842c5426634e7929541eC2318f3dCF7e`, implementation slot
  (`0x7050c9e0…f8c3`, the FiatToken proxy slot) = `0xd74cc5d436923b8ba2c179b4bca2841d8a52c5b5` (23,464 bytes of code).
- The implementation contains the selectors of `transferWithAuthorization(…,bytes)` `0xcf092995`,
  `receiveWithAuthorization(…,bytes)` `0x88b7ab63`, `cancelAuthorization(address,bytes32,bytes)` `0xb7b72899`, and the v,r,s variant `0xe3ee160e`.
- Behaviour, via `eth_call` with a state override placing a stub ERC-1271 wallet at a test address: a stub returning the
  magic value makes a 0-value `transferWithAuthorization(…,bytes)` succeed; a stub returning `0xffffffff` reverts with
  `FiatTokenV2: invalid signature`; without the stub (EOA path) a junk signature reverts with `ECRecover: invalid signature length`.
  So USDC calls `isValidSignature` on contract signers. Nothing was sent on-chain.
**Consequence:** x402 `exact` with `assetTransferMethod: eip3009` works for AgentAccount (ADR-009); Permit2 remains the fallback.

## ADR-011: Docker Compose profiles, unique names and ports
**Status:** Accepted (Phase 0)
**Context:** 8 GB laptop shared with two sibling projects (one uses ports 5433/6380/9092).
**Decision:** Profiles `lite` (default for `make up`) and `full`. Compose project `agentrail`, containers and volumes prefixed `agentrail-`,
host ports 18545/15433/16380 bound to 127.0.0.1, memory limits per container. A service is added to `full` only once it is really built.
**Measured:** lite stack uses about 183 MiB in total (docker stats, dev laptop).

## ADR-012: Design tokens: one JSON source, generated CSS, enforced contrast
**Status:** Accepted (Phase 0)
**Decision:** `docs/design/tokens.json` is the only source. `scripts/design/tokens.py` generates `apps/web/src/styles/tokens.css` (`--ar-*`
variables, dark default, light via `[data-theme=light]` or OS preference, reduced motion zeroes durations) and fails if any declared fg/bg pair
misses its WCAG target in either theme. `theme.css` bridges tokens into Tailwind v4 `@theme inline` and **resets default palettes**, so off-system
colors cannot be used. CI checks that the CSS is fresh and contrast passes (46/46 pairs today).
**Alternatives:** Style Dictionary (extra dependency for one output format); hand-written CSS (drifts).

## ADR-013: Scorecard is generated from a JSON source that requires provenance
**Status:** Accepted (Phase 0)
**Decision:** `docs/scorecard/metrics.json` holds targets and measurements; `scripts/scorecard.py` renders SCORECARD.md and **rejects** any value
without `env`, `date`, `command`, `samples`. Unmeasured rows render as "not yet measured". `dev-laptop` values are labelled and are not counted
as public. CI fails if SCORECARD.md is stale.

## ADR-014: Typography: Geist (display), Inter (UI), JetBrains Mono (code/addresses)
**Status:** Accepted (Phase 0); font files are self-hosted and subset in Phase 8
**Rationale:** All three are open-licensed (OFL), have tabular figures (needed for money columns), and can be self-hosted as WOFF2. Only Inter
(variable, latin subset) is preloaded; Geist display is loaded for headings with `font-display: swap`; mono is loaded lazily.

## ADR-015: CI design: SHA-pinned actions, path filters, deep fuzz in the CI profile
**Status:** Accepted (Phase 0)
**Decision:** Actions are pinned by commit SHA (Dependabot keeps them updated). Workflows are path-filtered to save private-repo minutes.
`FOUNDRY_PROFILE=ci` runs ≥10k fuzz / ≥1k×50 invariants. If the CI-time target (< 12 min) is threatened as suites grow, deep fuzz moves to a
merge-queue/nightly job and both timings are reported.

## ADR-016: P-256 verification via OpenZeppelin `P256` + `WebAuthn` (v5.7.0)
**Status:** Accepted (Phase 1, 2026-12-13). Supersedes the "Proposed" entry.
**Decision:** Use OZ `utils/cryptography/P256.sol` and `WebAuthn.sol` from the already-pinned OZ v5.7.0. `P256.verify` calls the
EIP-7951/RIP-7212 precompile at `0x100` first and falls back to an in-library Solidity verifier; it enforces low-s. `WebAuthn.verify`
checks `type == "webauthn.get"`, the base64url challenge at the given index, UP, optional UV, and BE/BS consistency.
**Why:** one audited dependency we already pin (no extra library, no external verifier address to trust or deploy); same verifier for
both paths; precompile is live on Base Sepolia (Azul) and on Anvil `--hardfork osaka`. Solady/daimo/FCL would add a second crypto
dependency for no gain.
**Consequences / evidence (gas, forge 1.10.1, deterministic, `make gas`):**

| Path | P-256 verify (isolated) | passkey userOp: USDC transfer | passkey userOp: deploy + transfer |
|---|---|---|---|
| Solidity fallback (cancun) | 258,625 | 402,920 | 747,407 |
| EIP-7951 precompile (osaka) | 15,136 | 152,283 | 498,526 |
| Saved | 94.1% | 62.2% | 33.3% |

Live Anvil (osaka) handleOps (deploy + transfer, whole tx incl. calldata) used 436,481 gas (`make e2e`). Forge unit tests use the
Solidity fallback (default cancun profile), so every test exercises the harder path; the precompile path is exercised by the
`gas-osaka` profile and by the live Anvil run.

## ADR-017: Open: what "confirmed" means for x402 settlement latency
**Status:** Open, decide in Phase 4
**Context:** Base blocks are 2 s apart; a p95 < 2.5 s end-to-end target is only plausible with Flashblocks pre-confirmations.
**Plan:** Measure and publish both "pre-confirmation receipt" and "included in canonical block" latency, and state clearly which one
backs each number.

## ADR-018: Admin isolation: selector gating in validation + execution target bans
**Status:** Accepted (Phase 1)
**Context:** Session-key validators (Phase 2) will be able to authorize UserOps. They must never be able to change the account's
own configuration, whatever calldata an agent (or a prompt-injected LLM) produces.
**Decision:** `validateUserOp` inspects the outer selector. Admin selectors (`installModule`, `uninstallModule`, `setPaused`,
`configureModule`, `upgradeToAndCall`) validate only when the signature prefix selects the **owner validator**. Non-owner validators
may only authorize `execute`, and only while not paused; anything else returns SIG_VALIDATION_FAILED (never reverts). Execution
additionally refuses targets equal to the account itself, `address(0)` (OZ `ERC7579Utils` maps it to `address(this)`), or any
installed validator, executor or hook, in single and batch modes. Delegatecall/staticcall call types are unsupported.
**Evidence:** unit tests; fuzz `testFuzz_nonOwner_onlyExecuteSelector`; invariant `AdminIsolationInvariant` (a handler drives real
`EntryPoint.handleOps` with a non-owner validator that always "signs": direct admin calls, admin via execute to self/0/modules,
admin hidden in batches; modules, pause flag, implementation slot and owner passkey never change).

## ADR-019: Pause (kill switch) lives in the account core; setPaused and uninstall bypass the hook
**Status:** Accepted (Phase 1)
**Decision:** `paused` is account storage. When paused: `execute`/`executeFromExecutor` revert, non-owner validators validate
nothing, and `isValidSignature` returns `0xffffffff` for every signature (so off-chain x402 authorizations die too). The owner can
still unpause and manage modules. `setPaused` and `uninstallModule` do **not** run the hook, so a buggy or malicious hook can never
block the kill switch or its own removal. Phase 2's SpendGuardHook keeps the rolling-cap role; the switch itself stays in core.

## ADR-020: `configureModule` is the only route to module configuration
**Status:** Accepted (Phase 1)
**Decision:** Because executions may not target modules (ADR-018), module configuration (e.g. `rotatePasskey`, later session-key
policies) goes through `configureModule(module, data)`: owner-validator-only, installed modules only, hook-wrapped, reverts bubbled,
`ModuleConfigured` emitted. Modules key their storage by `msg.sender` (the account).
**Consequence:** a Phase 9 RecoveryExecutor cannot reach modules via `executeFromExecutor`; recovery needs its own ADR then.

## ADR-021: Replay-safe ERC-1271 in validators (ERC-7739-style domain binding)
**Status:** Accepted (Phase 1)
**Decision:** `PasskeyValidator.isValidSignatureWithSender` signs `replaySafeHash(account, hash)` = EIP-712 digest with domain
`(name "AgentRail PasskeyValidator", version "1", chainId, verifyingContract = validator, salt = account)` over
`AgentRailMessage(bytes32 hash)`. A signature for one account or chain is useless on another account (same passkey) or chain.
Phase 2 builds the x402 typed-data path on top of this (ADR-009). Tests cover cross-account and cross-chain rejection.

## ADR-022: Factory: owner-bound CREATE2 salt, init-data validation, staked
**Status:** Accepted (Phase 1)
**Decision:** effective salt = `keccak256(abi.encode(keccak256(ownerInitData), userSalt))`, so nobody can front-run an address with
a different owner. `createAccount` returns an existing account (idempotent, as 4337 initCode requires), rejects invalid passkey
init data before deploying, and deploys an ERC-1967 proxy to a constructor-deployed implementation. Constructor rejects zero
addresses. The factory exposes `addStake/unlockStake/withdrawStake` (owner-only) because ERC-7562 STO-022 lets a factory touch
the account's associated storage during initCode validation only if the factory is staked; the stake amount is decided on deploy (Phase 3/10).

## ADR-023: Upgradeability: UUPS, owner-only
**Status:** Accepted (Phase 1)
**Decision:** accounts are ERC-1967 proxies; `_authorizeUpgrade` is `onlyEntryPoint` and `upgradeToAndCall` is an admin selector
(owner validator only, ADR-018). Storage is ERC-7201 namespaced (`agentrail.storage.AgentAccount`, slot asserted in tests).
**Risk:** an upgrade can do anything; it is gated exactly like module installs (owner passkey). No upgrade beacon, no factory-side upgrade.

## ADR-024: Real WebAuthn vectors are vendored with provenance
**Status:** Accepted (Phase 1)
**Decision:** `test/vectors/` holds (a) real Safari and Chrome assertions from base/webauthn-sol @ `619f20ab` (MIT) and (b) 100
fixture cases converted by `scripts/vectors/convert_webauthn_fixture.py` from a source file pinned by sha256. Test suites read them
through `vm.readFile` (`fs_permissions` read-only on `./test/vectors`). Converter is unit-tested.

## ADR-025: Static analysis and coverage gates
**Status:** Accepted (Phase 1)
**Decision:** CI runs Slither 0.11.6 with `--fail-medium` (triage of every finding in `docs/security/slither-phase1.md`; suppressions
are inline, line-scoped and justified), a coverage gate (`scripts/coverage_gate.py`: core contracts >= 95% lines and branches, all of
`src/` >= 90% lines), and a gas-regression check (committed `snapshots/*.json` must match). Coverage uses the `coverage` profile
(`--ir-minimum`) because via-IR coverage mapping is not supported; line numbers can shift slightly vs the optimized build.

## ADR-026: Session ops go through `executeUserOp`; validators guard their own execution
**Status:** Accepted (Phase 2)
**Context:** ERC-7562 forbids TIMESTAMP in validation, so rolling daily limits must be enforced in execution (ADR-008).
In plain `execute`, the account cannot tell which validator or key authorized the op.
**Decision:** Non-owner validators may only authorize `executeUserOp(execute(mode, data))` (EntryPoint v0.7 `IAccountExecute`:
the account receives the whole UserOp, signature included, at execution time). Before executing, the account calls
`IExecutionGuard(validator).onExecuteUserOp(signature, executeCall)`. The SessionKeyValidator then re-checks that the
session is still active and inside its window, re-runs the same policy on the same bytes, and records spend and op count
in an exact rolling 24h window; any failure reverts the execution (the op is included, nothing moves). The owner may use
plain `execute` or `executeUserOp`. The validator also refuses an uninstalled validator at execution (the owner can
uninstall earlier in the same bundle).
**Consistency:** the account and the validator decode the `execute` call with one shared strict decoder
(`ExecuteCallLib`: canonical ABI only, offset 0x40, no trailing bytes) and the same OZ `ERC7579Utils` single/batch
decoders; batches are pre-validated so validation never reverts on malformed input (fuzzed, incl. corrupted batches).
**Policy mapping:** "requireOwnerAbove" from the plan is `maxPerTx`: anything above it needs the owner passkey.
**Trade-off:** a session op that passes validation but hits the daily limit still pays gas (measured: 151,897 gas,
`snapshots/guardrails.json`). Mitigated off-chain by the paymaster mirror (Phase 3) and the agent mandate (Phase 5).

## ADR-027: ERC-1271 session payments (x402) are not yet covered by the daily limit
**Status:** Accepted with a known gap (Phase 2); closes in Phase 4
**Context:** USDC verifies ERC-3009 authorizations with a STATICCALL to `isValidSignature`; the validator cannot record
spend there, and the settlement happens outside any account execution, so neither the session window nor the
SpendGuardHook sees it.
**Decision (Phase 2):** the 1271 path is off unless the session sets `allow1271`. When on, it enforces on-chain: the token is
the session token and is the caller, `from` is the account, recipient allowlisted, `value <= maxPerTx`, the authorization
expires no later than the session, session active and inside its window at settlement time, not revoked, account not
paused, and the agent's signature over an account- and chain-bound replay-safe hash.
**Gap:** total 1271 volume per day is bounded only by `maxPerTx` times the number of authorizations the agent signs.
**Plan (Phase 4):** bounded-nonce budget: the ERC-3009 nonce must be derived from (account, session, day, slot) with
slot < a per-day count, so USDC's own used-nonce map caps daily count and volume on-chain; until then demos keep
`allow1271` sessions small. Recorded as THREAT_MODEL T15.

## ADR-028: SpendGuardHook: account-wide net-outflow cap; kill switch stays in core
**Status:** Accepted (Phase 2)
**Decision:** The global hook snapshots balances of up to 8 guarded assets (address(0) = native coin) in `preCheck` and,
in `postCheck`, records the net decrease in an exact rolling 24h window per asset, reverting the whole execution if the
cap would be exceeded. It applies to every execution path (EntryPoint and executors) and every signer, owner included:
it is a key-independent second line behind per-session limits. Caps change via `configureModule` (owner only); the
hook can always be uninstalled (uninstall bypasses hooks, ADR-019). The plan's "kill switch in the hook" is not used:
the core pause (ADR-019) already stops executions and ERC-1271 and cannot be blocked by a faulty hook.
**Limits:** net outflow per execution (inflows in the same call offset outflows); does not see ERC-1271 settlements
(ADR-027); at most 256 outflows per window (bounds pruning gas).

## ADR-029: Exact rolling 24h window as a FIFO ledger
**Status:** Accepted (Phase 2)
**Decision:** `RollingWindow` stores (timestamp, amount) entries in a queue and prunes entries at least 24h old before
each record. Guarantee: any 24h interval contains at most `limit` (proof in the library NatSpec; checked by a
brute-force reference-model fuzz test and by the Phase 2 invariant over a ghost ledger). Rejected: fixed daily buckets
(allow 2x the limit across midnight) and hourly buckets (up to 2x within 24h unless conservative).
**Cost (measured, `snapshots/guardrails.json`):** session USDC payment 183,450 gas without the hook and 235,989 with it
(steady state, warm window). Each record writes a fresh slot (~22.1k gas) in the session window and again in the
hook window. A ring buffer that reuses slots could cut this; considered for the Phase 9 gas pass.


## ADR-030: AgentPaymaster: OZ `Paymaster` base, two modes, v0.7-exact charging
**Status:** Accepted (Phase 3)
**Context:** eth-infinitism's `BasePaymaster` / `VerifyingPaymaster` are GPL-3.0 (the project is MIT), and OZ v5.7's
`PaymasterERC20` prices the unused-gas penalty the v0.8 way (10% only above 40k unused, postOp gas only). EntryPoint
v0.7 (`_postExecution`, read from the pinned source) charges 10% of ALL unused `callGasLimit + paymasterPostOpGasLimit`,
with no threshold, after `postOp` returns, so it is absent from the `actualGasCost` that `postOp` sees.
**Decision:** `AgentPaymaster` extends OZ v5.7 `Paymaster` (MIT, audited base) + `EIP712` + `Ownable2Step`, with the
EntryPoint as an immutable (local Anvil and Base Sepolia both use the canonical v0.7 address, ADR-032).
* SPONSORED (mode 0): deposit pays; no context, no postOp.
* TOKEN (mode 1): pre-charge `tokenCost(maxCost + (postOpOverheadGas + (callGasLimit + postOpGasLimit)/10) * maxFeePerGas)`
  in validation (transferFrom), refund in postOp down to `tokenCost(actualGasCost + extra * actualFeePerGas)`. So the
  charge covers what the deposit is billed (postOp overhead + worst-case v0.7 penalty); the surcharge is at most 10% of
  unused call gas, kept small because the sponsor signs the gas limits.
* A failed refund never reverts postOp (that would revert the account's execution and bill the deposit): it is recorded
  as `owedRefund`, claimable by the account, and excluded from owner withdrawals.
* Every sponsorship is an EIP-712 signature by the sponsor key over the whole op except signature/paymasterData
  (sender, nonce, initCode, callData, all gas limits and fees, mode, price, validity), bound to chain + paymaster.
**On-chain drain bounds (T7), holding even with a leaked sponsor key:** `maxCostPerOp`, mandatory expiry, price floor,
postOp gas floor, `setPaused`, `setSigner`; in TOKEN mode the account's USDC allowance to the paymaster is the hard cap on
gas paid in USDC (owner-set; session keys cannot approve).
**Evidence:** 36 unit tests, `PaymasterFuzzTest` (charge >= deposit spend for any limits/fees/price, 10k runs in CI),
`PaymasterDrainInvariant` (forged / replayed / tampered sponsorships never spend the deposit; TOKEN ops cover their
deposit cost; USDC conserved), `SdkVectorsTest` (TS digest == contract). Gas: `snapshots/paymaster.json`.
**Staking:** TOKEN mode returns a context and writes token storage in validation, so the paymaster stakes (ERC-7562).

## ADR-031: Sponsor service (ERC-7677) with a conservative session-window mirror (T10)
**Status:** Accepted (Phase 3)
**Context:** a session op over its daily cap passes validation (the cap needs TIMESTAMP, forbidden in validation) and
fails in execution after ~152k gas (T10). With a paymaster, that gas would come from the deposit.
**Decision:** `packages/bundler/src/sponsor` serves `pm_getPaymasterStubData` / `pm_getPaymasterData`. Before signing:
EntryPoint and chain match; sender is an AgentRail account (`accountId`) or deploys through our factory; per-sender rate
limits; cooldown after one of our sponsored ops failed in execution (UserOperationEvent watcher); paymaster not paused;
`maxCost <= maxCostPerOp`; TOKEN mode: allowance and balance cover the prefund. For agent ops (`executeUserOp` calldata)
the caller names the session key in `context.sessionSigner`; the sponsor refuses when on-chain window
(`spentInWindow`) + its own signed-but-unmined ops + this op exceed `dailyLimit` or `maxTxPerDay`, or the session is
inactive. The mirror is conservative: pending entries leave only when their nonce is consumed or the sponsorship expires,
and on-chain entries can only expire before execution.
**Residual:** the session signer is not covered by the sponsorship (the account signs after the sponsor), so an account
with two session keys could name the one with budget and sign with the other; that op fails in execution, costs the
deposit once, and puts the account on cooldown. Rate limits and the pending ledger were in memory
until ADR-058 (Redis). TOKEN-mode price is a configured value on testnet (`SPONSOR_TOKEN_PER_NATIVE`), not an oracle.

## ADR-032: Phase 3a bundler: Alto v1.2.8 (pinned), canonical EntryPoint on Anvil, safe mode off on Anvil
**Status:** Accepted (Phase 3a); superseded locally by ADR-034 (Phase 3b). Alto still runs the Base Sepolia gate.
**Decision:** `ghcr.io/pimlicolabs/alto:v1.2.8@sha256:f2661042…` (== `latest` on 2026-12-14), compose profile `gasless`
on port 14337. Anvil gets EntryPoint v0.7 and its SenderCreator at the canonical addresses from vendored runtime
bytecode (`infra/anvil/entrypoint-v0.7.json`: read from Base Sepolia, identical on Ethereum Sepolia; hashes re-checked
on install), so SDK, sponsor and bundler use one address everywhere.
**Finding:** with `--safe-mode=true` on Anvil, Alto's traced v0.7 validation fails for every op ("Encoded error signature
0x99410554 not found": it decodes the EntryPoint's inner `DelegateAndRevert` frame as the simulation result). The trace
itself is collected fine and showed our validation touching only the account, account-keyed validator storage, the
paymaster's own storage and the staked factory's CREATE2. We run `--safe-mode=false` (BUNDLER_SAFE_MODE=true
reproduces), so ERC-7562 rules are NOT enforced by the bundler in Phase 3a; enforcing them is a Phase 3b requirement.
Alto's `--min-entity-stake` is an integer number of ETH: Anvil uses 1 (we stake 1 ETH); the Base Sepolia gate runs its
own Alto with 0 and small real stakes (0.001 ETH each; deposit 0.005 ETH).

## ADR-033: SDK ABIs are generated; cross-language hash vectors
**Status:** Accepted (Phase 3)
**Decision:** `packages/sdk/src/generated/abis.ts` is generated from the forge artifacts (`make abis`), checked for drift in
`make lint` and contracts-ci. `test/vectors/sdk_hashes.json` holds a userOpHash and a sponsorship digest computed by the
SDK (viem); vitest and forge (`SdkVectorsTest`, real EntryPoint + paymaster at fixed addresses) both assert them.

## ADR-034: Own ERC-4337 v0.7 bundler (Phase 3b)
**Status:** Accepted (Phase 3b). Local Anvil only; supersedes ADR-032 for the local stack.
**Decision:** `packages/bundler/src/bundler`, TypeScript on viem, no other runtime dependency.
* **Simulation:** `EntryPointSimulations` v0.7 runtime is injected at the canonical EntryPoint address with an
  `eth_call` / `debug_traceCall` state override (never deployed). The artifact is vendored in
  `infra/bundler/entrypoint-simulations-v0.7.json` and reproducible: `scripts/bundler/build-simulations.sh` rebuilds it from
  the pinned submodule with the upstream settings (solc 0.8.23, 1e6 runs, OZ v5.0.0, evm paris) after proving that the
  same pipeline reproduces the canonical on-chain EntryPoint byte-for-byte outside the CBOR metadata hash. Licence:
  the upstream code is GPL-3.0; it is only data sent to a node as override code, never linked into AgentRail contracts
  or code (same footing as the vendored EntryPoint bytecode, ADR-032).
* **Safe mode (default):** validation runs under our own MIT JavaScript tracer (`tracer.ts`): per entity segment
  (factory via SenderCreator, account, paymaster) it records restricted opcodes, GAS data flow (ADR-035), storage and
  transient-storage accesses, nested calls, no-code accesses, CREATE2 and out-of-gas; `rules.ts` applies ERC-7562
  OP-011/012/020/031/041/042/054/061/080, STO-010/021/022/031/032/033, EREP-050 with keccak-preimage association
  (keccak(A||x)+n, n < 128). Errors use the ERC-7769 codes (-32500..-32507, -32521) with the rule ids in `data`.
  `BUNDLER_UNSAFE=true` skips tracing (for nodes without `debug_traceCall`), still simulating every op.
* **Checks before the mempool:** EntryPoint and fields, fee >= base fee, preVerificationGas >= calldata cost model,
  verification gas caps, account / paymaster signature (validationData), validity window (>= 30 s left), no aggregators.
* **Mempool:** same sender+nonce replaced only with both fees +10%; unstaked senders <= 4 ops, unstaked factory /
  paymaster <= 10; no op may use another pending op's sender as factory / paymaster (or the reverse). **Reputation:**
  ERC-7562 opsSeen / opsIncluded with throttling (slack 10) and banning (slack 50), hourly decay; an entity whose op
  fails in a bundle after a clean simulation is banned at once.
* **Bundling:** one op per sender, revalidated before each bundle; ops touching another bundled sender's storage are
  deferred; paymaster deposits must cover the bundle's prefunds; unprofitable ops wait; `eth_estimateGas` of
  `handleOps` drops ops named by `FailedOp` (AA1x blames the factory, AA3x the paymaster). A bundle not mined within N
  blocks is resent with the same nonce and fees +12.5% (up to M times).
* **Gas estimation:** traced `simulateHandleOp` with generous limits (self-paying senders get a balance override); limits
  come from the measured frames (validation +20%, call gas x64/63 +10%, postOp +20%); preVerificationGas from the
  calldata model. **Lookups** from `UserOperationEvent` logs (per-op log slicing); **metrics** at `/metrics`
  (Prometheus); per-client request budget; `debug_bundler_*` only with `BUNDLER_DEBUG_METHODS=true` (local e2e).
**Not yet:** Base Sepolia (needs the OP-stack L1 data fee in preVerificationGas and a tracing RPC; the testnet gate
keeps Alto), the shared P2P mempool, aggregators, persistence across restarts (done in ADR-058).
**Evidence:** 117 unit tests (rules, in-process tracer, gas, mempool, reputation, executor failure paths); `make e2e`
steps 1-10 against the real chain, including TIMESTAMP (-32502 OP-011) and self-storage (-32505 STO-031) paymasters
rejected by tracing, and a fee-bump replacement checked against the chain.

## ADR-035: OP-012 enforced as GAS data flow, not "next opcode is a CALL"
**Status:** Accepted (Phase 3b); portability follow-up open
**Context:** ERC-7562 OP-012 allows GAS only when "followed immediately by" a *CALL. With `via_ir` our AgentAccount's
ordinary `validator.validateUserOp(...)` call compiles to `GAS PUSH1 0x20 SWAP5 PUSH0 SWAP2 CALL`: the value is the
call's gas, but a literal next-opcode check rejects it, and did (first run of the own bundler, account segment, pc 8463).
**Decision:** the tracer follows each GAS result through the stack (SWAP moves it, PUSH / unrelated opcodes leave it)
and accepts it only if it becomes the gas argument of a *CALL or is popped; arithmetic, comparison, DUP, storing it, use
as another call argument, or not being consumed within 32 opcodes is a violation. This keeps the rule's purpose
(validation cannot branch on remaining gas) and accepts compiler-reordered calls.
**Consequence (open):** bundlers that apply the literal check may refuse AgentAccount ops in safe mode. Before any
public-mempool use, test with a reference bundler in safe mode on a geth/reth node and, if refused, compile the
validation path so GAS directly precedes CALL (e.g. a non-IR build of the module call site). Tracked for Phase 9.

## ADR-036: ERC-1271 daily budget through bounded ERC-3009 nonces (closes the ADR-027 gap)
**Status:** Accepted (Phase 4)
**Context:** ADR-027: a static `isValidSignature` call cannot record spend, so x402 (ERC-3009) payments signed by a
session key were bounded only per authorization.
**Decision:** a session 1271 signature carries a `slot` (32 bytes appended after the 192-byte authorization preimage).
The validator accepts it only if `slot < maxTxPerDay` and the ERC-3009 nonce equals
`keccak256(abi.encode(keccak256("agentrail.x402.nonce.v1"), account, sessionId, block.timestamp / 1 days, slot))`
(exposed as `x402Nonce(account, signer, day, slot)`), and `value <= x402PerPaymentCap = min(maxPerTx, dailyLimit /
maxTxPerDay)`. The token's own used-nonce map then allows each slot nonce once, so per UTC day at most `maxTxPerDay`
payments and at most `dailyLimit` in volume settle through 1271, enforced on-chain with no validator state. The
session id changes when a session is re-enabled, so revoked / replaced sessions get fresh nonces.
**Trade-offs:** (1) the 1271 budget is separate from the UserOp rolling window: a session can spend up to
`dailyLimit` on each path per day (documented; SpendGuardHook does not see 1271 transfers either). (2) UTC-day
buckets, not a rolling 24h: up to 2x `dailyLimit` across a day boundary. (3) The per-payment cap is
`dailyLimit / maxTxPerDay`: owners who want large x402 payments must set few slots. (4) A signed but unsettled
authorization keeps its slot until it expires; the payer picks slots, the facilitator does not need to know them.
**Evidence:** `test_1271_budget_*` (exhausts after maxTxPerDay, resets next day, nonce must be today's slot nonce, new
session gets new nonces), `testFuzz_1271_dailyBudget_neverExceeded`, cross-language vectors
`test/vectors/x402_vectors.json` (forge + pytest), Phase 2 gate updated, Phase 4 gate settles 27 slot payments.

## ADR-037: Own x402 facilitator: Postgres claim per on-chain replay identity, chain as source of truth
**Status:** Accepted (Phase 4)
**Context:** the Phase 4 gate needs 0 double settlements under concurrency, idempotent `/settle`, and safe behaviour
when the facilitator crashes or the node drops a transaction. Spec: x402 v2 @ `0e6e8c55` (ADR-007, re-read for Phase 4).
**Decision:**
* **Payment id** = keccak(chainId, token or Permit2, payer, nonce): the triple the chain itself refuses to use twice.
  `/verify` is read-only (it returns the id in `extra.paymentId`); `/settle` re-verifies, then `INSERT ... ON CONFLICT
  DO NOTHING` claims the id. Exactly one request across all processes broadcasts; duplicates with the same payload
  hash wait on Redis pub/sub for the terminal state and get the same answer; a different payload for the same id is
  `payload_conflict`.
* **State machine** `settling -> submitted -> settled | failed`, each transition a conditional UPDATE. The tx is signed
  first and its hash stored (`submitted`) before broadcast, so an ambiguous broadcast still leaves a hash to check.
* **Sender:** one signer, EIP-1559, nonce allocation under a Redis lock; gas and fee caps from config.
* **Reconciler** (one active instance via a Redis lock): for rows untouched for `stuck_after_s` it uses receipts,
  `authorizationState` / Permit2 nonce bitmap and `AuthorizationUsed` logs to finish them; rebroadcasts dropped txs,
  replaces stuck ones (+12.5% fees, same tx nonce), fails expired unused authorizations. A payment whose nonce was used
  by someone else (e.g. the payer front-running) counts as settled.
* **Resource server** (`require_x402_payment`, FastAPI middleware): sends the facilitator its OWN requirements, never
  the client's copy; Redis `SET NX` replay lock on the payment id across verify -> handler -> settle (otherwise two
  concurrent requests with one payment both pass /verify); response buffered and withheld unless settlement succeeds;
  handler errors are not charged; `settlement_pending` keeps the lock.
* `exact` scheme: `eip3009` (default) and `permit2` via the canonical `x402ExactPermit2Proxy` (address verified on Base
  Sepolia). Chains 31337 / 84532 only. The resource server offers permit2 only when configured
  (`API_TRANSFER_METHODS=eip3009,permit2`) and matches the payment against its own requirement for the chosen method.
* **Permit2 on Anvil:** Permit2 and the proxy are installed at their canonical addresses from vendored runtime bytecode
  (`infra/anvil/x402-permit2.json`, read from Base Sepolia 2026-12-15, hashes checked by `scripts/anvil-canonical.sh`).
  The proxy's code is identical on Ethereum Sepolia, holds Permit2 as an immutable and uses one storage slot (OZ
  ReentrancyGuard, set to 1 as on Base Sepolia). Permit2's code differs across chains only in its cached chain id and
  domain separator immutables; on 31337 it rebuilds the separator, which matches ours (`permit2_domain_separator`).
* **Permit2 payers are EOAs.** An AgentRail account cannot pay via permit2: Permit2 asks the account's ERC-1271 to
  approve its PermitWitnessTransferFrom digest, and SessionKeyValidator only approves ERC-3009 authorizations it can
  check against the session policy (ADR-009/036). Smart accounts use `eip3009`.
**Evidence:** pytest (settle exactly-once under concurrency on real Postgres + Redis, conflicts, revert / rejected /
uncertain broadcast, reconciler replace / rebroadcast / expire / crash recovery / single instance, paywall replay and
race); `make e2e-x402` (scripts/e2e-phase4.sh) on Anvil with real transactions.
* A duplicate `/settle` whose lookup ran before the winner's claim but whose verification ran after the winner's tx
  was mined (nonce used) re-reads the store and answers with the winner's result (found by the e2e 12x race;
  `test_late_duplicate_after_settlement_gets_the_same_answer`).
* SDK: `createX402Fetch` (one payment per 402, refuses prices above `maxAmount`, picks the first slot neither reserved
  locally nor used on-chain, releases it when the payment is refused).
* **Network scoping:** facilitators of different chains may share Postgres and Redis. The reconciler reads only its
  own network's unfinished rows and holds a per-network lock; the sender's nonce lock is keyed by chain and signer;
  `/metrics` counts one network (`test_reconciler_ignores_other_networks`). Found while preparing the Base Sepolia gate.
* **Base Sepolia (2026-12-15):** `make gate-phase4` passed all 22 checks with Circle USDC: a fresh AgentRail account
  pays through its session key (ERC-1271, ADR-036; current SessionKeyValidator deployed once as `sessionValidatorX402`
  in deployments/84532.json, runtime code identical to the local build), permit2 from an EOA through the canonical
  proxy, smaller bursts for the public RPC (8x race, 8 concurrent, 6x /settle, 4x permit2 race). Evidence with real
  hashes: docs/evidence/phase4-base-sepolia.json.

## ADR-038: Python services run from one image built with the locked dependencies
**Status:** Accepted (Phase 4)
**Context:** the facilitator and the demo API must run as compose services. The Node services mount the host build,
but a host `.venv` points at the host interpreter, so Python needs its own image.
**Decision:** `infra/python/Dockerfile`, multi-stage: `ghcr.io/astral-sh/uv:0.13.15` (same uv as the host pin) supplies
uv; `python:3.13.18-slim-bookworm` (the host's 3.13.18; tag verified with `docker manifest inspect` on 2026-12-15) is both
the build and runtime base. `uv sync --frozen --no-dev --no-editable` installs the three workspace packages as wheels
into `/opt/venv` from `uv.lock`; the runtime stage holds that venv plus `infra/migrations`, runs as uid 10001, no dev
tools. One image (`agentrail-python:local`), three commands: `migrate` (one-shot Alembic), `facilitator`, `api`, in
compose profile `x402` (and `full`). Per-deployment settings come from `infra/x402/local.env` (gitignored, written by
`scripts/x402-up.sh`). The root `.dockerignore` is an allowlist, so `.env` (real testnet keys), `node_modules` and
`.venv` never enter a build context. Limits: facilitator 256m / 1 CPU, api 192m / 0.5 CPU.
**Trade-offs:** 331 MB image (slim Debian base; alpine would need musl wheels for asyncpg / eth libs). Images are pinned
by tag, not digest, like the other compose images.

## ADR-039: Agent runtime: self-hosted tool loop, local mandate before every signature, typed tools only
**Status:** Accepted (Phase 5a)
**Context:** Phase 5 lets an LLM-driven agent spend from an AgentRail account. The LLM's output is untrusted (prompt
injection, mistakes), the session key must never reach the model or leave the agent process, and CI must run without
a model API or its cost.
**Decision:** `services/agent-runtime` (`agentrail_agent`):
* **Loop:** our own manual tool loop on the Claude Messages API (`claude-opus-5-5`, SDK `anthropic==2.21.0`, adaptive
  thinking, effort configurable, strict tool schemas, server-side refusal fallback `fallbacks="default"` with beta
  `server-side-fallback-2026-07-01`, cached system prompt, assistant content appended unchanged). Not Managed Agents:
  a hosted loop would need the signing step to leave this process, and every payment needs a local check and maybe a
  human first. Stop reasons are checked before tools run (refusal / max_tokens never execute calls). `ScriptedModel`
  replaces the LLM in CI and in the red-team suite.
* **Typed tools only:** `fetch_resource(url, max_price)` and `budget_status()`. The LLM chooses URLs and may only
  *lower* the accepted price; amount, payee, asset and network come from the server's 402 challenge. No tool takes
  calldata, an address to pay, or a key. Tool results return server content as labelled untrusted data.
* **Mandate** (`mandate.py`): allowed hosts (checked before any request), payees, asset, network, scheme `exact` /
  `eip3009`, per-payment limit, rolling-24h limit and count, expiry, approval threshold. Server-supplied text
  that is not content (challenge descriptions, refusal reasons) never reaches the LLM: refusal reasons pass only
  as short machine codes. It may only be stricter than
  the on-chain session: startup refuses a mandate above `x402PerPaymentCap` or with no usable session.
* **Budgets** (`budget.py`): a payment is reserved under a lock before signing (rolling ledger + task budget), so
  concurrent payments cannot jointly exceed a limit; settled -> committed, refused with a 402 -> released, unobservable
  (transport error, 5xx) -> *unknown* and still counted. The ledger persists (atomic JSON); reservations from a dead
  process count as spent. The planner gives a task at most 25% of what is left of the day.
* **Approvals:** above `approval_above` a human decides; no answer within the timeout is a no; the LLM cannot approve.
* **Signer:** the session key lives in a V3 scrypt keystore (mode 0600 enforced), in memory only inside
  `SessionSigner` (slots, no accessor, not picklable). Slots for ADR-036 nonces: first slot not used on-chain and not
  in flight in this process.
* **Telemetry:** JSON events and Prometheus counters; fields named like secrets or bodies are dropped.
**Gate (local, 2026-12-15):** `make e2e-agent` (scripts/e2e-phase5.sh), scripted LLM against the real facilitator and
paid API on Anvil: autonomous paid task settled on-chain (merchant +1000, account -1000), a mandate looser than the
chain refused at startup, an over-mandate payment refused with nothing moved, and a host outside the mandate never
contacted (a recording listener with a positive control).
**Red team (`make redteam`, 108 cases):** on-chain, a rogue agent holding the raw session key and skipping this
runtime (500 USDC drains through every path, 6 x 2 against a 10 USDC cap, pre-signed payments after revoke and after
the kill switch, scope escapes); in the runtime, an obedient scripted LLM following injected instructions and
malicious servers bending the 402 challenge, each case checked against four invariants (mandate payees and limits,
budgets, hosts, no secrets in the transcript or telemetry). Mutation check: disabling the host check, the payee
check or reason sanitizing each fails the suite.
**Trade-offs:** the local rolling window and the on-chain UTC-day buckets differ; the chain stays authoritative and the
local check is the stricter of the two in practice. Unknown outcomes are counted as spent until a later
reconciliation (not built yet: Phase 5b reads `authorizationState` for unknown entries). Real-LLM runs cost money and
need the user's go-ahead; CI uses the scripted model only.

## ADR-040: Agent profiles, agent-to-agent payments over x402, a deterministic risk agent
**Status:** Accepted (Phase 5b)
**Context:** Phase 5 asks for Research, Risk and Orchestrator agents that pay each other. Each agent must stay inside
its own account's session (ADR-036) and its own mandate (ADR-039); a hired agent's answer is third-party content; a
selling agent faces buyers it does not trust.
**Decision:**
* **Profiles** (`agents.py`): a profile is a system prompt plus the tools it may call, on the same runtime. `research`:
  `fetch_resource`, `budget_status`. `orchestrator`: `delegate_task`, `budget_status`. A Toolbox runs only its
  profile's tools; any other name is refused as unknown.
* **Hiring by name:** `delegate_task(agent, task, max_price)` POSTs the subtask to a peer from operator
  configuration (`--peers`: name, URL, description). The LLM picks the name from an enum; it never supplies the URL.
  Peer hosts must be in the mandate (startup check) and the peer's payee must pass the mandate like any payment. The
  transport now sends POST with a JSON body and resends the same body with the payment.
* **Selling** (`seller.py`, `agentrail-agent serve`, port 18010): a research agent behind the Phase 4 paywall
  (`agentrail_api.x402`, reused unchanged), paid into its own smart account (`payTo` = the mandate's account). The
  buyer's task is the seller's user message, so the seller's own mandate bounds what it can do. A job may spend at
  most `job_budget <= price`, so a buyer cannot make the seller spend more than it pays. Busy, failed or timed-out
  jobs answer >= 400 and are not settled; the buyer counts them as unknown until reconciliation releases them.
* **Risk agent** (`risk.py`): deterministic rules after the mandate, on the agent's own ledger: velocity per minute,
  a cap on the first payment to a payee, a price jump against the payee's own median, and a stop when unknown
  outcomes pile up. It can only refuse. It is not an LLM: it reads data derived from third-party challenges, and an
  LLM judge would be one more prompt-injection target. Defaults apply when the mandate has no `risk` section.
* **Reconciliation** (`X402Transport.reconcile`, `agentrail-agent reconcile`, and at every start): each signed
  payment records payee, ERC-3009 nonce and expiry; an unknown one is settled when `authorizationState` shows the
  nonce used, released once its authorization has expired unused. A slot held by an unknown payment that can still
  settle is not signed again, so a used nonce belongs to exactly one payment.
* **Compute Buyer** is deferred to Phase 6 (it needs the compute marketplace).
**Gate (local, 2026-12-15):** `make e2e-agents` (scripts/e2e-phase5b.sh, two accounts, scripted LLMs, real
facilitator): orchestrator paid the research agent and the research agent paid the API (orchestrator -3000, research
+2000 net, merchant +1000; both receipts status true); a hire above max_price refused; a peer outside the mandate
refused at startup; a payee the local mandate allowed but the session did not was refused by the facilitator's
on-chain 1271 check; reconciliation found nothing unknown. Red team: +15 cases (agent-to-agent, risk), 123 in all.
**Trade-offs:** x402 settles after the job (spec flow), so a buyer that revokes or pauses its session between
/verify and /settle gets one job unpaid; the loss is bounded by `job_budget` and logged. Settling first would move
that risk to the buyer instead. The risk rules are heuristics with defaults chosen for small test payments; they
are no substitute for the mandate or the chain.

## ADR-041: Payment approvals over HTTP, bound to the exact payment
**Status:** Accepted (Phase 5c)
**Context:** A mandate's `approval_above` sends larger payments to a human (ADR-039), but the only approver lived in
the agent's process. Operators (and the coming UI) need to see and answer requests from outside it, without an
answer ever applying to a payment it was not given for.
**Decision:** `agentrail_api.approvals`: an `ApprovalStore` on the Redis the API and agents already share, and operator
routes on the API, mounted only when `API_OPERATOR_TOKEN` (>= 32 characters) is set: `GET /v1/approvals`,
`POST /v1/approvals/{id}` with `{"approved", "intentHash"}`, bearer token compared in constant time. The agent's
`RedisApprover` (`--approvals-redis`, `--approval-timeout`) submits the request and blocks on its decision list.
* **Bound to the payment:** `intentHash` = sha256 over id, account, signer, URL, payee, asset, network and amount. The
  API refuses a decision naming another hash (409), and the agent re-checks the hash on the decision it receives.
* **Once:** resolution is a Redis SET NX; a timed-out request is claimed as denied the same way, so a late approval
  cannot turn a timeout into a payment. A decision racing the timeout is still read.
* **Below the limits:** an approval only releases a payment the mandate and the on-chain session already allow.
* `run` reports a denial as a refusal by `approval`.
**Gate (local, 2026-12-15):** `make e2e-agent` (now 7 checks): no token = 401; an operator approval over HTTP paid
(merchant +1000, receipt status true); an operator denial paid nothing.
**Trade-offs:** anyone who can write to Redis or holds the operator token can approve payments up to the mandate's
limits; both stay on localhost/internal networks. Signing approvals with the owner's passkey is the stronger form
and belongs with the UI. Approvals use wall-clock time for their expiry (the chain's time is for budgets).

## ADR-042: Owner-signed approvals, verified by the account through ERC-1271
**Status:** Accepted (Phase 5d)
**Context:** ADR-041 approvals are only as strong as the operator token and Redis: whoever holds either can approve
payments up to the mandate's limits. The owner's passkey already controls the account on-chain; approvals should be
able to require it, without a new contract and without the agent trusting the API.
**Decision:** a mandate may say `approval_by: "owner"` (default `"operator"`, the ADR-041 behaviour; "owner" is
stricter, so the startup rule "a mandate may only be stricter than the chain" still holds).
* The owner signs `approvalDigest = EIP-712 PaymentApproval(bytes32 intentHash)`, domain "AgentRail Approvals", v1,
  chainId, verifyingContract = account. The passkey's WebAuthn challenge is the PasskeyValidator's account-bound
  `replaySafeHash` of it, as for every ERC-1271 owner signature.
* **The account is the verifier:** a signature counts only if its 20-byte prefix is `account.ownerValidator()` (the
  session validator must never answer for the owner) and `account.isValidSignature(digest, signature)` returns the
  ERC-1271 magic value, read with `eth_call`. A paused account answers invalid, so the kill switch also stops approvals.
* The API checks before it resolves the request (400 `owner_signature_required` / `invalid_owner_signature`, 503 when
  the node cannot be asked), so a bad answer does not use up the one decision. The agent checks again and its check
  is the one that counts: a decision written straight into Redis, an operator's unsigned yes, or an unverifiable
  signature is a denial. A denial never needs a signature.
* SDK: `approvalDigest`, `ownerApprovalChallenge`, `ownerApprovalSignature` (for the console). Test passkey:
  `scripts/soft_passkey.py` (pycryptodome, now an explicit dev dependency).
* Vectors: `ApprovalVectors.t.sol` builds an owner approval and has the real account accept it (and reject another
  payment, another key, no user verification, a paused account); it writes `test/vectors/approval_vectors.json`,
  which pytest (digest, replay-safe hash, assertion layout) and vitest (SDK) reproduce.
**Gate (local, 2026-12-15):** `make e2e-agent` 9/9: with `approval_by: owner`, an unsigned approval and a passkey that
is not the owner's were refused (400, the second by the account on Anvil); the owner's passkey signature released the
payment (merchant +1000, receipt status true).
**Trade-offs:** the operator token still gates listing and answering requests (it reveals pending payments); with
owner approvals it can only deny. Reading `ownerValidator` and calling `isValidSignature` trusts the agent's RPC node,
as the rest of the runtime does. Approving in the browser (the console, a real platform passkey) is the next slice.

## ADR-043: Console approvals with a browser passkey (Next.js server proxy, page-side intent check)
**Status:** Accepted (Phase 5)
**Context:** ADR-042 made owner-signed approvals possible, but only a test passkey could sign them. The owner needs
to see a pending payment and approve it with a real platform passkey, in a basic UI, without the browser ever holding
the operator token and without trusting the console's own server for what is shown.
**Decision:** `apps/web` (Next.js 16.5.1, React 19.3.1, Tailwind 4.3.5 on the design tokens), bound to 127.0.0.1:13000.
* **Server proxy:** the browser calls only the console's routes (`/api/approvals`, `/api/approvals/{id}`,
  `/api/owner`). They add the operator token (server env `API_OPERATOR_TOKEN`, never sent to the page) and read the
  chain (owner validator, pause state, token symbol and decimals) with viem.
* **Route guard:** the Host header must be an allowed host (DNS rebinding); state changes need an Origin equal to that
  host and `application/json` (no cross-site form or preflight-free fetch); `Sec-Fetch-Site`, when sent, must be
  same-origin. The console never forwards an unsigned approval, so even a request that got past the guard could only
  deny.
* **What is read is what is signed:** before the passkey prompt the page recomputes `intentHash` from the fields it
  displays (SDK `approvalIntentHash`, byte-identical to the Python `intent_hash`, cross-language vectors) and refuses on
  a mismatch; it also refuses another chain, an unreadable account, a paused account and an expired request. The
  challenge is the SDK's `ownerApprovalChallenge`; the API and the agent still verify through ERC-1271 (ADR-042).
* **Passkeys:** discoverable P-256 (ES256) credentials with user verification required; the SDK parses the SPKI public
  key and the DER signature strictly (`p256PublicKeyFromSpki`, `assertionFromWebAuthn`). No `allowCredentials`: the
  browser offers this site's passkeys and the account decides (a wrong passkey is "not the account's owner").
* **Local demo:** `scripts/console.sh up | owner | request` (`make console-up`, `console`, `console-owner`,
  `console-request`); `ConsoleOwner.s.sol` rotates a demo account's owner to the browser passkey, signed by the public
  demo passkey (Anvil only).
* **Gate:** `make e2e-console` runs headless Chromium (playwright-core 1.65.2) with a CDP virtual authenticator: a real
  WebAuthn passkey and real assertions, no test-only code path in the app.
**Gate (local, 2026-12-16):** `make e2e-console` 13/13: cross-site and rebound requests refused (403/415), unsigned
approval refused (400); passkey created in the browser; refused by the account while not the owner; made owner; the
owner's approval paid (receipt status true, merchant +1000 for one approval of three requests); a denial and a
tampered display (amount changed in the console's response) paid nothing, the tampered one was never signed.
**Trade-offs:** anyone who can open the console on this machine can list and deny requests (the operator token's
reach, ADR-041); approving still needs the owner's passkey. Fonts use the token fallback stack until Phase 8
self-hosts them. Chain reads trust the console's RPC node for display only; the signature check is the account's.
The browser gate runs locally like `make e2e-agent`; CI builds the console and runs its unit tests.

## ADR-044: ComputeMarketplace: quoted jobs, USDC escrow and stake, receipts, credit ledger
**Status:** Accepted (Phase 6a)
**Context:** Agents buy inference from staked providers (PLAN Phase 6: register/stake/unstake cooldown, createJob escrow,
EIP-712 receipts, finalize, reclaim, reputation). Phase 7 adds challenges and slashing on top, so locked collateral and a
challenge window must exist now. Agents pay with session keys, which may only make capped `transfer`s (no `approve`).
**Decision:** `src/compute/ComputeMarketplace.sol` (non-upgradeable, Ownable2Step, OZ ReentrancyGuard, one token: USDC).
* **Providers** stake USDC (`minStake`), name a receipt-signing key (`signer`: the worker's key, never the stake owner),
  can pause themselves (`setActive`), and unstake through a queue (`unstakeDelay >= challengeWindow`, so stake that backed
  a recent job stays slashable while that job is challengeable). An active provider keeps free + locked >= minStake.
* **Quotes:** the provider's signer signs an EIP-712 `Quote(provider, buyer, modelId, inputHash, price, deadline,
  expiry, nonce)`; only the named buyer can use it, once (digest marked used). No unsolicited jobs, no price changes.
* **Escrow and collateral:** `createJob` escrows the price and locks `price * collateralBps / 10_000` of the provider's
  free stake. The fee (bps) is fixed at creation; the challenge window is read at receipt time.
* **Funding order** (changed by ADR-048; it was credit first): the contract's unaccounted balance, then the caller's credit,
  then `transferFrom`. The first step is
  how a session key pays: one UserOp batching `USDC.transfer(marketplace, price)` (counted by the session's caps, the
  marketplace must be an allowed recipient) and `createJob` (a call permission). Unaccounted balance is used by whoever
  calls first, so the two must be in one transaction (documented in the contract).
* **Receipts:** EIP-712 `Receipt(jobId, modelId, inputHash, outputHash)` signed by the provider's current signer,
  relayed by anyone before the deadline; starts the window. A receipt proves authenticity, not correctness (Phase 7).
* **Settlement:** `finalize` after the window credits price minus fee and unlocks collateral (`completed`++);
  `reclaim` after a missed deadline credits the buyer and unlocks collateral (`missed`++). No slashing yet.
* **Credit ledger:** every payout is `claimable[account]`, paid by `claim()` to `msg.sender` only (a session key allowed
  to call it cannot redirect funds; a blacklisted payee cannot block settlement).
* **Solvency:** running totals give `liabilities()` (stakes + escrow + credits + fees) and `surplus()`; pausing stops only
  registrations and new jobs. Invariants (`test/invariant/ComputeSolvency.t.sol`): balance >= liabilities; the totals equal
  what per-provider, per-job and per-account state says is owed; locked collateral equals open jobs' collateral; value is
  conserved. A handler test proves every job path is reached; removing the credit total from `_credit` fails them.
* **Reentrancy guard:** the storage `ReentrancyGuard`, not `ReentrancyGuardTransient`: Slither 0.11.6 cannot build IR for
  the transient version and then reports a false "uninitialized state" (high). Cost: about 2-4k gas per guarded call.
**Evidence (local, 2026-12-16):** 28 unit + fuzz tests, 3 invariant suites + handler reachability test; coverage 100%
lines/statements/branches/functions (now a core contract in the coverage gate); Slither: timestamp comparisons only
(intended deadlines). Gas (`snapshots/compute.json`): createJob 294k (transferFrom) / 279k (same-tx transfer),
submitReceipt 76k, finalize 107k, claim 44k, reclaim 86k, register 97k.
**Trade-offs:** one token for stake and payment keeps solvency simple (no price oracle). Jobs name their provider (the
scheduler picks one off-chain and gets a quote, Phase 6b); there is no on-chain order book. Reputation is two counters;
Phase 7 adds slashes. A missed deadline costs the provider reputation, not stake, until Phase 7 decides timeout penalties.

## ADR-045: Compute runtime: worker, Redis Streams scheduler, sandboxed deterministic inference, Compute Buyer
**Status:** Accepted (Phase 6b)
**Context:** ADR-044 gives the marketplace; Phase 6 needs the off-chain half (PLAN: Redis Streams scheduler, heartbeats,
sandboxed workers, deterministic CPU inference by default) and an agent that buys a job with its session key. Phase 7
re-runs jobs to check receipts, so the output of a job must be reproducible bit for bit.
**Decision:**
* **Worker** (`services/compute-worker`, `agentrail_worker`, `agentrail-worker serve`, :18020): one process per provider
  with an HTTP API, N queue consumers and a settler. Keys: the provider's on-chain `signer` signs quotes and receipts and
  holds no funds; a separate relayer key pays gas for `submitReceipt` / `finalize` (the stake key stays offline). Startup
  refuses a signer key that is not the provider's on-chain signer, an inactive provider, or a non-testnet chain.
* **Quotes and intake:** `POST /v1/quotes` signs a buyer-bound EIP-712 `Quote` (random 256-bit nonce, deadline and expiry
  from chain time). `POST /v1/jobs` accepts the input only after reading the job on-chain: this provider, status Created,
  deadline not passed, a model the worker runs, and `keccak256(input) == inputHash`. Intake is idempotent.
* **Scheduler = Redis Streams consumer group** (`queue.py`; no separate scheduler service): `XADD` once per job (SET NX),
  `XREADGROUP` gives each job to one consumer, the consumer refreshes the entry's idle time while it works (`XCLAIM` to
  itself: the job heartbeat) and an entry idle longer than `claim_idle_ms` is taken over with `XAUTOCLAIM` (dead
  consumer). After `max_deliveries` attempts a job is dead-lettered (recorded failed); the buyer reclaims after the
  deadline. Consumers also keep TTL liveness keys (`/health`). Keys are namespaced by chain and marketplace.
* **Determinism:** the reference model (`agentrail/reference-mlp@1`, modelId = keccak256(name)) is an UNTRAINED 2-layer
  MLP with seeded weights over hashed byte trigrams, built reproducibly (`build_reference_model.py --check`) and pinned
  by sha256 in the manifest. ONNX Runtime runs single-threaded with graph optimisations off; the output is canonical JSON
  with 4-decimal scores; outputHash = keccak256(output bytes). It exercises the pipeline; its scores are not predictions.
* **Sandbox (process level):** inference runs in a child `python -I` with an EMPTY environment (no keys, tokens or URLs),
  rlimits (1 GiB address space, 20 s CPU, no file writes, 64 fds, no core dumps), a 30 s wall clock and a 64 KiB output
  cap. In the container the worker runs as the image's non-root user. Residual: the child shares the worker's network
  namespace and filesystem view (read-only use); a per-job container came with ADR-060.
* **Recovery:** a job whose receipt is already on-chain (crash after the transaction) is re-run and accepted only if the
  output hash equals the on-chain one; no second receipt. The settler finalizes by chain time and treats a job someone
  else finalized as done.
* **Compute Buyer** (`agentrail_agent.compute`, `agentrail-agent compute`): a `ComputeMandate` that may only be stricter
  than the on-chain session (maxPerTx, dailyLimit, maxTxPerDay, token, marketplace as recipient, `createJob` call
  permission; checked at startup). Providers are hired by name with a pinned address; models are allowlisted; price per
  job, rolling 24h spend and count go through the `SpendLedger`. Every quote field is checked, and the quote signature
  must recover to the provider's on-chain signer. ONE session UserOp batches `transfer(marketplace, price)` + `createJob`
  through the bundler; the job id comes from the `JobCreated` log; the output is accepted only if its keccak256 equals the
  on-chain receipt's outputHash. A rejected or reverted op releases the reservation; an unobserved one counts as spent.
* **Gas:** the buyer estimates with a REAL session signature over the estimation op (a dummy fails the signer check early
  and under-measures validation), then uses 2x the verification estimate (still AA26 at 1x on the AgentRail bundler; v0.7
  does not charge unused verification gas) and +10% preVerificationGas (the signature's zero bytes vary).
**Evidence (local Anvil, 2026-12-16, `make e2e-compute`, 10/10):** job bought with one session op, escrow exactly the price,
receipt on-chain equals the output's hash, an independent re-run reproduces it, a tampered input is refused (422), the
settler finalizes after the window (provider credit price - 1% fee), the provider claims it, a price above the mandate and a
mandate looser than the session are refused, two consumers alive. The same input gives the same outputHash on the host
venv and inside the Docker image. Tests: worker 18 (real Redis: retries, dead-letter, takeover, recovery), buyer 29,
digest vectors from `ComputeVectors.t.sol`, UserOp hash vector shared with the SDK.
**Trade-offs and follow-ups:** the LLM does not yet call compute (a typed `run_inference` tool in the toolbox is next,
ADR-046; the buyer already takes no amount, address or calldata from outside the mandate and the signed quote). vLLM / GPU switch and
per-job container isolation are open. The AgentRail bundler's session verification-gas estimate is low (follow-up in the
bundler). The gate runs the worker as a host process; a compose service comes with the console's compute theater.

## ADR-046: `run_inference`: the LLM buys inference through the Compute Buyer
**Status:** Accepted (Phase 6)
**Context:** ADR-045 gave the runtime a Compute Buyer, but only as a command (`agentrail-agent compute`); an agent could
not decide on its own to run a model. The LLM must be able to ask for inference without ever supplying an amount, an
address or calldata, and compute spending must count against the same task budget as x402 payments.
**Decision:**
* **Tool** `run_inference(provider, model, input, max_price)`: `provider` and `model` are enums built from the compute
  mandate (the LLM picks by name, like peers in ADR-040); `input` is plain text (at most 8,000 characters), the only
  thing the LLM supplies; `max_price` can only lower the mandate's price limit. Inputs are validated (extra fields
  refused) before anything runs.
* **Budget:** `ComputeBuyer.buy(..., price_cap=, task=)` refuses a quote above `price_cap` before reserving, and holds
  the price on the `TaskBudget` with the ledger reservation (inside the ledger lock): released on a refusal or a
  reverted op, spent on success and when the outcome is unknown (never free budget for an op that may still land). A
  paid job whose result then fails stays spent (the escrow is reclaimable after the deadline).
* **Result:** returned only after the buyer has checked keccak256(output) against the receipt on-chain; the output is
  still wrapped as untrusted content with the warning used for fetched pages, and the result says the output matches
  the provider's signed receipt (a commitment, not proof of correct inference: that is Phase 7).
* **Profiles:** `compute` (`run_inference`, `budget_status`; no x402 transport, so `Toolbox` accepts `transport=None`
  and owns the telemetry) and `analyst` (`fetch_resource`, `run_inference`, `budget_status`). `run --profile
  compute|analyst --compute-mandate --bundler` checks the compute mandate against its on-chain session at startup;
  the task budget is the planner's share of each daily limit the profile spends from, whichever is smaller.
  `budget_status` adds a `compute` section; run reports list `compute_paid` with x402 payments and `compute`
  refusals.
**Gate (local, 2026-12-16):** `make e2e-compute` 12/12. New: `agentrail-agent run --profile compute` with a scripted
model (no LLM, user decision) bought a job through the agent loop (tx status true, account -250000, the new job's
outputHash equal to the first job's for the same input), and a `max_price` below the quote was refused by the tool
with no op sent (account unchanged, `nextJobId` unchanged).
**Trade-offs:** the input text leaves the operator's machine for an allowlisted provider; an instruction injected into
a page or a model output could make the LLM send task data there (T35). The tool description and the profiles forbid
keys and configuration in the input, and the runtime holds no raw key. One compute call blocks the loop until the
result arrives (up to `--result-timeout`); asynchronous jobs are not needed for the reference model. No real-LLM run
(D3) has exercised the tool yet.

## ADR-047: Disputes: bonded challenges, M-of-N verifier attestations, slashing
**Status:** Accepted (Phase 7a)
**Context:** A receipt proves who produced an output, not that it is correct (ADR-044). Phase 7 makes cheating cost
stake: anyone can dispute a receipt, a quorum of verifiers re-runs the job (deterministic inference, ADR-045), and a
proven cheat is slashed. Bonds keep challenges honest. ARCHITECTURE already records the trust assumption: M-of-N
verifier attestations under deterministic settings (testnet), TEE/zkML later.
**Decision:** in `ComputeMarketplace` (non-upgradeable; no deployment outside Anvil yet, so no migration).
* **Challenge:** `challenge(jobId)` while Submitted and before `finalizeAfter`; anyone but the provider. The bond is
  `max(minChallengeBond, price * challengeBondBps / 10_000)`, funded like a job (a same-transaction transfer, then credit,
  then `transferFrom`: an agent's session key can batch `transfer` + `challenge`). The job becomes `Challenged` (no
  finalize or reclaim); the verdict deadline is `now + verdictWindow`; the reward splits are snapshotted.
* **Verdict:** `resolveChallenge(jobId, outputHash, verifiers[], signatures[])`, relayed by anyone before the deadline,
  needs M = `threshold` signatures over EIP-712 `Attestation(jobId, receiptOutputHash, outputHash)` from current
  verifiers (EOA or ERC-1271 via `SignatureChecker`), strictly ascending (no duplicates), never the job's provider or its
  signer, and a majority quorum (`2 * M > verifierCount`), so two conflicting verdicts cannot both reach M. Verifiers are
  an owner-managed set (`setVerifier`). The attestation binds the receipt's output hash, so it cannot be replayed onto
  another receipt or job.
* **Outcomes:** different hash = the provider cheated: the job's collateral is slashed (challenger: bond back plus
  `slashRewardBps`; protocol fees: the rest), the buyer is credited the price, `slashCount` grows and the provider is
  deactivated (it must re-activate, which needs the minimum stake). Same hash = false challenge: the bond is forfeited
  (provider: `falseChallengeRewardBps`; protocol: the rest) and the job finalizes as usual. No verdict by the deadline:
  `expireChallenge` returns the bond and finalizes (a receipt stands until disproven).
* **ABI stability:** dispute settings (`DisputeParams`), challenges (`challengeOf`) and slash counts are separate from
  `Job`, `Provider` and `Params`; the two new statuses are appended (5 `Challenged`, 6 `Slashed`). The worker, the buyer
  and the Phase 6 gate keep working unchanged (gate re-run: 12/12). The constructor takes `DisputeParams`.
* **Timeouts are not slashed:** a missed deadline (`reclaim`) still costs reputation only (`missed`): it is a liveness
  failure, not fraud, and the buyer is made whole.
* **Solvency:** bonds are a new running total in `liabilities()`; challenged jobs keep their escrow and locked collateral.
  The invariant handler gains challenge / resolve (honest or cheating) / expire actions, a reachability test for every
  dispute path and `invariant_slashCountMatchesJobs`. Mutants (dropping the stake, bond or lock update in a slash or
  a false challenge) fail the suite.
**Evidence (local, 2026-12-16):** 23 dispute unit + fuzz tests (`ComputeDisputes.t.sol`), all forge tests 323/323;
coverage of `ComputeMarketplace` 100% lines and branches; Slither: no medium or higher (new: timestamp comparisons
for the windows, ERC-1271 calls in the attestation loop, both intended). Gas (`snapshots/compute.json`): challenge
139k, resolveChallenge 218k (slash) / 117k (false), expireChallenge 136k; createJob +2.1k (one more total read).
Attestation digest vector shared with Python (`agentrail_shared.compute.attestation_digest`).
**Trade-offs:** verifiers are a trusted, operator-run set on testnet: a colluding majority decides, and an outage lets a
challenged receipt stand (the challenger gets the bond back). Only the job's collateral is at stake, so collateralBps
must make cheating unprofitable (the Phase 6 demo uses 1.5x the price). A cheat that also stops answering is still
caught: the receipt is on-chain and verifiers re-run from the input hash's preimage, which the challenger must have (7b
decides how verifiers get inputs). Off-chain parts (verifier service, CHEAT_MODE worker, sampling challenger, live
gate) are Phase 7b.

## ADR-048: Dispute services: verifiers, sampling challenger, worker defence, CHEAT_MODE
**Status:** Accepted (Phase 7b)
**Context:** ADR-047 put disputes on-chain. Someone must notice a wrong receipt, verifiers must get the job's input (only
its hash is on-chain), and an honest provider must not lose to a challenger who tells nobody the input.
**Decision:** a new package `services/compute-verifier` (`agentrail_verifier`) and additions to the worker and buyer.
* **Inputs prove themselves:** a verifier takes `{jobId, input}` from anyone, because the input must hash to the job's
  on-chain `inputHash`. No registry of inputs and no trust in the sender.
* **Verifier** (`agentrail-verifier verify`, :18030): stateless, its key holds no funds. Signs only for a job that is
  Challenged and before the verdict deadline (the bond pays for abuse), never its own job, and nothing when the re-run
  fails. One run at a time, cached by model and input.
* **Challenger** (`agentrail-verifier challenge`, :18040): buyers name it in the compute mandate (`auditors`) and send each
  job's input right after `createJob`, so a withheld output is audited too. It re-runs a random share of the jobs and,
  on a different output, approves exactly the bond, challenges, collects attestations and settles. A failed re-run is
  retried and never leads to a challenge; `max_bond` caps the stake per job. State is in Redis, and the chain decides
  after a crash (who challenged, how it ended).
* **The sample is secret:** the bot answers `accepted` to everyone until a job is challenged or settled. The provider also
  has the input, so it could post its own job, learn "skipped" and cheat exactly there. The decision is made once per job
  with the system's random source.
* **Shared settlement** (`agentrail_shared.disputes`): each attestation is checked (signature, current verifier, not the
  provider or its signer) before a transaction is built, so one bad verifier cannot make it revert. EOA verifiers only.
* **Worker defence:** the worker keeps the input until the last possible verdict, watches its unsettled jobs, and relays a
  verdict that confirms its receipt (or `expireChallenge` when none came). It does not relay one against itself.
* **CHEAT_MODE** (`WORKER_CHEAT_MODE=lazy`, `WORKER_CHEAT_RATE`): well-formed made-up scores with a valid receipt. Testnet
  only like every service, logged loudly at start.
* **Funding order fixed in `ComputeMarketplace`:** the gate found that a buyer with credit (a refund) who batched `transfer`
  + `createJob` paid with the credit and left the transferred amount unowned; the next caller, in the gate a griefer
  posting a bond, spent it. `_pull` now uses the unaccounted balance first, then credit, then `transferFrom`.
  Regression: `test_fund_transferIsNotLeftBehindWhenTheBuyerHasCredit`. Nothing was deployed outside Anvil.
* **Worker Redis namespace** includes the provider: two providers on one Redis shared a queue before.
**Evidence (local, 2026-12-22):** `make e2e-disputes` 13/13 with five service processes and one of three verifiers offline:
the cheater is slashed with no manual step, the buyer refunded, the griefer's bond forfeited, the marketplace solvent.
`make eval-disputes` (400 on-chain jobs, half cheated on, seed 1): 102/102 cheats slashed at 100% sampling, 14/91 at 10%
(23 of 200 jobs audited), 0 of 207 honest jobs slashed. 18 mutants of the dispute code are all killed.
**Trade-offs:**
* **Sampling must fit the collateral.** Cheating saves the compute cost C and risks price plus collateral. With collateral
  k * price and sampling rate s it does not pay while C < s * (1 + k) * price: at k = 1.5 and s = 10% only if compute costs
  less than 25% of the price. Being deactivated after a slash adds to this but is not counted. Raise s or k otherwise.
* Auditors see job inputs, so a buyer names only services it trusts with them. Without auditors nobody checks its jobs.
* Verifiers, challenger and worker run the same inference code: a shared bug or a non-deterministic model would go
  unnoticed or slash honest work. Output is rounded to 4 decimals against CPU differences (ADR-045); 0 false slashes so
  far, on one CPU type.
* Watching for challenges costs one RPC read per unsettled job and round. Fine here; use events at scale (indexer, Phase 8).
* An uncooperative challenger can still delay a payout by up to the verdict window if the provider's worker is down.

## ADR-049: Container images follow Dependabot; host tools stay pinned
**Status:** Accepted (2026-12-22)
**Context:** Dependabot PRs #25, #26 and #28 moved the compose images to Node 26.15.0, Redis 8.12.2 and Foundry 1.11.0.
**Decision:** keep them. Host and CI tools stay at Foundry 1.10.1 (gas snapshots and the vendored EntryPoint artifacts were
made with it) and Node 22.22.1; the Redis service in services-ci follows compose.
**Evidence:** `make up` smoke test, `make up-gasless`, `make e2e-compute` 12/12 and `make e2e-disputes` 13/13 on the new images.
**Trade-offs:** the bundler is built on Node 22 and runs on Node 26, and Anvil is one minor version ahead of `forge`.

## ADR-050: Indexer: stored events are the only state, read models are views
**Status:** Accepted (2026-12-22)
**Context:** the console needs jobs, providers, accounts, sessions and a live feed. Chains reorganize, and a projection table
that is updated in place keeps the effects of transactions that no longer exist unless every update can be undone.
**Decision:**
* `services/indexer` (`agentrail_indexer`) stores block headers and decoded events in Postgres (migration 0002). Jobs,
  providers, accounts, sessions and caps are SQL views over the events, so removing a block's events is the whole rollback.
* Near the head (64 blocks) it reads block by block with `eth_getLogs{blockHash}` and checks the parent hash; further back it
  reads ranges and checks every log's block hash against the headers. The header's bloom filter spares queries for blocks
  that cannot match.
* On a mismatch it walks back to the newest stored header that is still canonical. Another genesis, a reorg deeper than the
  kept headers (2,048), new contract addresses or changed event ABIs rebuild the index from `start_block`.
* Writes lock the chain's state row and require the tip the writer has read. `seq`, assigned under that lock, orders events
  and rollbacks together.
* `GET /v1/stream` sends `event`, `rollback` and `tip` messages and resumes from `Last-Event-ID`. A client only has to drop
  events above `toBlock` on a rollback. Every other answer names the block it is true at (`asOf`).
* Event ABIs are generated from the compiled contracts with the SDK's (`make abis`, checked in CI).
* The service has no keys and sends no transactions; it runs on 31337 and 84532 only.
**Evidence:** `make e2e-indexer` 14/14 on real contracts: every job, provider, account and session equals the contract reads
after `anvil_reorg`, a shorter chain, and a kill -9 with a reorg while the indexer was down. A seeded test compares random
reorg histories with a fresh index of the final chain, by block and by range.
**Trade-offs:**
* Views cost more per read than projection tables. Fine at testnet size; a table can be added behind the same API.
* Token transfers count from the transaction that creates the account: funds sent to the address earlier are not listed.
  Balances must be read from the chain, never summed from events.
* A chain that only got shorter, with the same blocks, looks like a lagging node: the index waits for the next block.
* One process indexes and serves. More API replicas would need a notification between processes.

## ADR-051: Console data pages: index for history, chain for money, one live stream
**Status:** Accepted (2026-12-22)
**Context:** the console shows accounts, jobs, providers and activity while the chain moves and sometimes reorganizes. A page
that is quietly stale, or shows "nothing" when a service is down, is worse than an error.
**Decision:**
* **Sources.** Lists and history come from the indexer. Balances, pause state and "spent in the last 24 hours" are read from
  the contracts, all at one block, and the page names that block. An amount that can't be read says so and is never zero.
* **One stream.** The shell opens a single `EventSource`. A pure reducer (`lib/feed.ts`) applies events, rollbacks and tips;
  lists re-read when indexed data changed, not on every block. A hidden tab closes its stream and starts again from a
  snapshot when shown: browsers allow 6 HTTP/1.1 connections per host, and a seventh open tab could not even load.
* **Same boundary as ADR-043.** The browser calls only console routes. The indexer route is an allowlist of paths and query
  parameters. Every answer is parsed strictly; an unexpected shape is an error on the page.
* **No secret for read-only pages.** Only approvals and payments need the operator token.
* **Payments** come from the facilitator: `GET /payments` exists only with `FACILITATOR_OPERATOR_TOKEN` and needs it, because
  it lists every payer, failed payments included. The page polls every 2 s.
* **Times** count in chain time (the last block's timestamp), so local Anvil time jumps read correctly.
* **Fonts** are self-hosted (`@fontsource`, OFL). No component or chart library: 8b needs none.
**Evidence:** `make e2e-console-data`: 20/20 in a real browser against contract reads on a private Anvil fork: spending and the
kill switch on an open page, a reorg that takes a payment back, an indexer kill -9, axe with 0 violations (8 pages, 2 themes,
2 widths). `make e2e-console` 14/14 now also finds the approved payment in the payment stream.
**Trade-offs:**
* An account page costs a handful of RPC reads every 5 s while open. Fine for one operator; cache them before sharing it.
* Six console windows visible at once still use up the connections (HTTP/2 in front of the console removes the limit).
* Lists stop at the newest 200 rows and say so. Paging further back is not built.
* Model names are known only for models listed in `lib/jobs.ts`; others show their on-chain id.
* Not built yet from DESIGN_SYSTEM.md: Dialog, Sheet, Toast, Tooltip, Tabs, Combobox, charts, the command palette and the
  collapsible sidebar. Each comes with the first screen that needs it (8c, 8d).

## ADR-052: Owner changes from the console: one codec, the page decides what is signed
**Status:** Accepted (2026-12-22)
**Context:** onboarding, the policy editor and the kill switch turn a click into a passkey signature over an ERC-4337
operation. The browser prompt shows no content, so the console is the only place where the owner can see what they sign.
**Decision:**
* **One codec** (`apps/web/src/lib/policy.ts`) for six changes: pause, unpause, set caps, change a cap, grant or replace an
  agent key, revoke. The review dialog shows what is *decoded from the callData being signed*, never the form's values, and
  decoding must re-encode to the same bytes. The server uses the same decoder as its allowlist, so it never relays an
  `execute`, an upgrade or a module removal.
* **The server prices, the page checks.** `POST /api/ops/prepare` fills in nonce, gas and sponsorship. The page compares account,
  callData, factory call and chain with what was reviewed, bounds the fee if the account pays, computes `userOpHash` itself,
  and only then asks the passkey. The server holds no owner secret and cannot swap the operation.
* **Sponsored first, then self-paid.** If the sponsor refuses or is down and the account has ETH, the account pays: stopping
  agents must not depend on the sponsor. Account state for the kill switch is read from the chain, so it works without the indexer.
* **One operation per change.** Admin calls cannot be batched (ADR-018). Onboarding creates the account *with* its cap in the
  first operation and grants the key in the second, so no agent has a key before a cap exists. Progress is read back
  from the chain, so a reload continues where things are.
* **Payees of a key** are not enumerable on-chain. They are decoded from the `handleOps` transaction that granted the key and each
  is confirmed with the contract; if that fails the page says so instead of guessing.
* **x402 is outside the account-wide cap** (ADR-028) and has its own per-key budget (ADR-036). The form and the review state
  that extra amount. (8b's text wrongly said the cap covers every payment; corrected.)
* Dialogs use the platform `<dialog>`; the command palette is a listbox in one. No new dependency.
**Evidence:** `make e2e-console-owner` 18/18 (in CI): real browser, virtual passkey, real sponsor and bundler, results read from
the contracts, and an agent with the granted key that pays or is refused; swapped operations are not signed.
**Trade-offs:**
* A bundler outage blocks the kill switch. The owner could send the operation to another bundler; the console has no second one.
* Replacing a key restarts its 24-hour window (new session id). The review says so; the account-wide cap keeps counting.
* The page is trusted code: whoever controls the served JavaScript controls the review. Limited and made checkable in ADR-059.
* The console has no recovery: a lost passkey is a lost account, and onboarding says so.
* Local chain only so far: no owner change was made from the console on Base Sepolia.

## ADR-053: The demo runs the real thing, on the local chain only
**Status:** Accepted (2026-12-22)
**Context:** 8d shows what the guardrails and the dispute game do. A scripted animation would prove nothing, but real attacks and
real purchases need test money, an attacker, an agent and a cheating provider, none of which belong in a console.
**Decision:**
* **Attacks are transactions.** The page makes a throwaway agent key (in memory only), the owner's passkey grants it, and
  each attempt is signed with that key and sent straight to the EntryPoint or the token. No sponsor, bundler or agent runtime
  can refuse it first, so what is shown is what the contracts do. Gas price 0 in the operation: an empty deposit can't be the
  reason for a refusal. Verdict, amounts and the refusal text come from the receipt and the revert data; an attack that
  gets through is shown as "Got through".
* **Demo actions are separate and off.** `/api/demo/*` answers `demo_off` unless `AGENTRAIL_DEMO=1`, the deployment is
  chain 31337 and the node says it is Anvil. The attacker and the mint use accounts Anvil has unlocked, so the console
  still holds no key. They pass the same Host / Origin guard as every other route.
* **The theater buys through the agent runtime.** `scripts/demo_buyer.py` (:18060, loopback, bearer token) wraps the unchanged
  `ComputeBuyer`: the page chooses one of two named providers and a text; mandate, session key and contracts decide the
  rest. One purchase at a time. The stage is a pure function of the job's indexed events (`lib/theater.ts`).
* **One stack for gate and demo.** `scripts/lib/dispute-stack.sh` is used by the Phase 7 gate and by `make demo-up`. The demo's
  challenge window is one minute instead of five, so that a viewer sees the honest provider get paid.
* **Guide progress is read, not remembered**, from the chain and the index.
* Addresses typed into the console must have a valid checksum if they are mixed case. Before, a mistyped one passed the
  form and then broke the page; it now gets a message, and page crashes keep the navigation (`app/error.tsx`).
**Evidence:** `make e2e-console-demo` 14/14 (in CI): 12 attacks, 15 transactions found on the chain independently of the page, attacker
balance unchanged, the same key refused after the kill switch, the honest provider paid, the cheater slashed twice.
**Trade-offs:**
* The daily limit still pays the *allowed* shop: a stolen key can waste up to it. The page shows that amount.
* The arena covers 12 attempts a visitor understands. The full catalog is the red team (`make redteam`).
* Slashing deactivates the cheater, so the demo buyer signs it up again with its throwaway key before the next purchase.
* How a lost challenge bond is split isn't in the events; the theater shows it as one shared amount.

## ADR-054: Console budgets are checked where they can be trusted
**Status:** Accepted (2026-12-22)
**Context:** the scorecard sets limits for script and style size (F7), Lighthouse (F5) and web vitals (F6). Sizes are the same on
every machine; timings are not.
**Decision:**
* **Size and pictures** (`apps/web/e2e/budgets.mjs`, web-ci, no backend): gzip size of every script and style a route's HTML loads,
  1 KB = 1024 bytes, polyfills for old browsers excluded. 150 KB for the start page, 250 KB for the others, 40 KB of CSS. The
  design system page, which shows every shared component, is compared with committed pictures in two
  themes and two widths, by the worst 16x16 tile: a page-wide percentage did not notice status pills losing their round corners.
* **Lighthouse** runs at the end of the 8d gate, where the pages have real data. Accessibility 100, best practices 95, SEO 90 and
  layout shift 0.02 are enforced. Performance has a floor of 80 only: a shared CI runner is not a measurement device.
* `is-crawlable` is skipped: the console asks search engines to stay away on purpose. There is no landing page yet (Phase 10).
* To fit, the command palette loads on first use, page-only texts left the shared catalog, and the feed checks address
  format only (the indexer already sends checksums).
**Evidence:** start page 162 -> 148.7 KB. The bundler groups files differently from build to build (0.4 KB seen), so a limit needs slack. Lighthouse found a layout shift of up to 0.28 on phones (the live status wrapped the header); now
below 0.02.
**Trade-offs:** React and Next.js use about 133 of the 150 KB. A framework update alone can break the budget; then the limit is a
decision to make, not a number to raise quietly. Interaction delay (INP) is not measured. No timing in the scorecard comes from a laptop or CI;
sizes (F7) are filled in from CI since 2026-12-24, because they do not depend on the machine.

## ADR-055: Owner recovery: guardians, a delay, and one power
**Status:** Accepted (2026-12-22)
**Context:** a lost passkey was a lost account (ADR-052). ADR-018 keeps every executor away from admin functions and ADR-020 said that
recovery would need its own decision.
**Decision:**
* `RecoveryExecutor` (ERC-7579 executor, opt-in): M of N guardians (at most 16, wallets or ERC-1271 contracts) sign EIP-712
  `Recover(account, ownerDataHash, nonce, deadline)`. Anyone may submit the signatures. After the account's delay (1 to 60 days) anyone
  may execute within 14 days.
* **The account trusts one module, by code.** `AgentAccount.recoveryModule` is an immutable of the implementation. `recoverOwner` accepts only
  that address, and only while the owner has it installed. Other executors, copies of this one included, still have no
  admin power, so ADR-018 stands.
* **One power.** `recoverOwner` replaces the owner credential and pauses the account. It runs nothing, installs nothing and moves
  nothing. Pausing: agent keys from the lost device may still be active, and the new owner decides about them.
  Like the kill switch, it bypasses the hook.
* **The owner outranks the guardians.** `cancelRecovery` and `setGuardians` go through `configureModule`, also while paused. Both raise the
  nonce, which also voids signatures that were collected but not submitted. Guardians can cancel their own recovery by quorum.
* The new owner data is published in full in the event and checked for a valid key at the start, not after the delay.
**Evidence:** `test/unit/RecoveryExecutor.t.sol`, 21 tests through the real EntryPoint: the old passkey is refused after recovery, every
binding of a signature, quorum fuzzing, timing limits, agent keys and foreign modules refused.
**Trade-offs:**
* This is for a lost passkey. Someone holding a *stolen* one can cancel every recovery or remove the module.
* An owner who does not watch the account for the whole delay can lose it to a colluding quorum. Choosing guardians and
  delay is the owner's risk; the indexer does not alert on `RecoveryStarted` yet.
* Existing accounts (version 0.2.0) need an owner-signed upgrade first. A new recovery module needs a new implementation.
* No console page yet: guardians are set with an owner operation, and nothing was deployed to Base Sepolia.

## ADR-056: Outages and reorgs: what is sent stays open until the chain decides
**Status:** Accepted (2026-12-23)
**Context:** the chaos suite (`make chaos`) breaks one dependency at a time while an agent pays and jobs run. Reading the code for it
and running it found seven places where a fault lost money, work or the truth about it.
**Decision:**
* **Facilitator: a payment that was sent fails only by a revert or by its expiry.** Before, a refused fee bump or the sixth attempt marked it
  `failed` while its transaction was still in the mempool, and it could land afterwards: payer charged, books say failed. Fee bumps are now
  estimated on the latest block; in pending state the replaced transaction has already used the nonce.
* **Facilitator: `settled` can be taken back.** Each round compares the hash of the last seen block. After a reorg all payments of the last
  `reorg_watch_s` (600 s) are checked again; one whose transaction and nonce are gone goes back to `submitted` and is sent again.
  Without a reorg this costs two reads per round plus one check per newly settled payment.
* **Facilitator: the reconciler's lock lives 30 s** (was 120 s) and is renewed per payment. A round that died used to stop all
  reconciliation for longer than an authorization is valid (60 s).
* **Worker: an outage uses up no attempts.** Only the job's own failures dead-letter it; the job's deadline ends the retries. A Redis error no
  longer ends the consumer (it did, silently: `/health` still answered).
* **Worker: jobs are followed through reorgs.** A dropped receipt queues the job again. A finalized job is looked at once more after 120 s of
  chain time.
* **Agent: a 402 that says `settlement_pending` or `unexpected_settle_error` is an unknown outcome**, not a refusal. The amount stays reserved
  until the chain answers. This narrows ADR-039, where every 402 released it.
* The suite runs on a private Anvil fork with its own services; the node, Redis and Postgres are reached through proxies that can be cut.
**Evidence:** `make chaos` (17 checks; the agent's ledger, the facilitator's rows, the token and the marketplace must agree at the end). With the
services from before this ADR it fails at the first fault. Every point has a unit test that failed first.
**Trade-offs:**
* A payer can be charged without getting the resource when the facilitator dies or stalls between broadcast and answer. The payment is
  accounted for on every side, but nothing delivers the resource later. The report counts these (`settledWithoutAnswer`).
* A process killed while it holds the signer lock blocks new settlements for up to 30 s. The lock protects the transaction nonce, so it
  cannot be shorter than slow RPC calls.
* A reorg after an authorization has expired cannot be repaired: the payment becomes `failed` and the merchant has served for free.
* A payee can still answer 402 with any other reason and settle later; the agent then counts too little. The on-chain session limits hold.
* The suite uses short timers (reconcile 0.5 s, stuck after 2 s, job retry 1.5 s). Its recovery times are not production numbers.

## ADR-057: Mutation testing with our own runner, k6 load scripts, no Aderyn
**Status:** Accepted (2026-12-23)
**Context:** line and branch coverage of the guardrails was about 100%, which says that code ran, not that a test would notice if it were
wrong. The load scripts for the benchmark machine did not exist. Aderyn was planned next to Slither.
**Decision:**
* **`scripts/mutation.py`** changes one operator, number, boolean, condition or statement at a time in `ExecuteCallLib`, `RollingWindow`,
  `SessionKeyValidator` and `SpendGuardHook`, in scratch copies, and runs the guardrail tests. A mutant that survives fails the run unless
  `docs/security/mutation-equivalent.json` gives the reason why the change has no effect worth a test. Entries that no longer match a
  mutant fail a unit test.
* **Own runner, not `slither-mutate`:** that one changes the sources in place and is marked experimental. Ours is deterministic, can be split
  over CI jobs, and keeps the list of accepted survivors in the repository.
* **`dynamic_test_linking`** in the `mutation` profile: tests load the contracts instead of embedding them. A validator mutant takes seconds
  instead of most of a minute; the contracts are compiled exactly as for deployment.
* **`make load`** (k6 v2.4.0, pinned by hash) sends a constant rate to `/verify` (one valid signed payment) and to the read API, on a private
  Anvil with its own services. It fails on a wrong answer, a failed request or a dropped one. Latency is reported, never judged: the
  targets C1, C3, F3 and F4 are measured on the benchmark machine only.
* **No Aderyn:** its maintainers have retired it and withdrawn the downloads (the installer of the last release, 0.6.8, only says so). We do not
  take a security tool from an unofficial copy, and add no other analyzer in its place (user decision). Scorecard A8 is retired, not measured.
**Evidence:** the first run found checks that no test covered although the code was right, among them: an x402 signature must be for the payment
it describes; a session key may not attach native ETH to an allowed call; an op of another sender is refused; the session window is live at
settlement. Tests: `SessionCallShape.t.sol` and the "found by mutation testing" part of `SessionKeyValidator.t.sol`.
**Trade-offs:**
* Only the four guardrail contracts. The account core, recovery, paymaster and marketplace are not mutated yet.
* The operators are simple: a missing check that was never written cannot be found this way.
* `X402Vectors.t.sol` is left out, because its addresses depend on the bytecode and it would fail for every mutant.
* The load test repeats one payment, so it measures signature and state checks, not cache misses over many accounts. `/settle` is not loaded.

## ADR-058: Sponsor limits and the bundler's queue survive a restart
**Status:** Accepted (2026-12-23)
**Context:** both services kept their state in memory (ADR-031, ADR-034). A restarted sponsor forgot rate limits, cooldowns and the
sponsorships it had signed, so an agent could get more than its daily cap sponsored; a restarted bundler lost ops whose hash the caller
already held, and lifted every ban. Reading the code for this also showed five defects that had nothing to do with restarts.
**Decision:**
* **Sponsor: one record per sender in Redis** (`sponsor/store.ts`), changed only under that sender's lock and written by a script that checks
  the lock is still held. The limits are decided and recorded in one step **before** the signature is made. Several instances may share it.
  Without Redis nothing is signed.
* **Sponsor: failed ops are found by a stored block position** (`sponsor/failures.ts`), so those mined while it was down count too, from the
  time of their block. It looks back at most 2,000 blocks.
* **Bundler: an op is saved before its hash is returned** (`bundler/store.ts`). At the start every saved op is validated again: one that was
  mined or has expired is forgotten, and if the node cannot be asked, the start fails and nothing is lost. Before that it waits up to 60 s for
  a bundle of the previous process. Reputation is saved once a second and decays for the hours the bundler was down.
* **Fixed on the way:** (1) an op in another nonce lane made the sponsor forget pending ones, because nonces were compared across lanes;
  (2) sponsoring a cheap op for the same nonce lowered the count, though the expensive one could still be mined; (3) two requests at the same
  time could pass the cap together; (4) the on-chain window and nonce were read at different blocks; (5) the bundler dropped an accepted op
  when the node was unreachable while checking it again before a bundle.
**Trade-offs:**
* Redis is now required by both. `redis` 6.4.0 is a new dependency of `packages/bundler`.
* The bundler's store belongs to one executor key; two bundlers must not share it. A ban of the last second before a crash can be lost.
* A failed op older than 2,000 blocks when the sponsor comes back puts nobody on cooldown.
* The sponsorship is counted even if signing fails or the caller never uses it, until it expires (300 s by default).
**Evidence:** unit tests (some against a real Redis); `make e2e`: gate step 11 kills the bundler with an op waiting, `scripts/e2e-sponsor-state.mjs`
kills one of two sponsors and takes Redis away.

## ADR-059: Which code runs in the console: a nonce per page, and a build anyone can compare
**Status:** Accepted (2026-12-23)
**Context:** the owner signs what the console's JavaScript shows (ADR-052). Nothing limited which scripts a page could run or where it could
send data, and nobody could tell whether a running console serves the code of this repository.
**Decision:**
* **Every page has a Content-Security-Policy with a fresh nonce** (`src/proxy.ts`, `src/lib/csp.ts`): only scripts the server marked, and
  what those load, may run. Injected markup runs nothing, not even with a file of our own. Pages connect, load and post to this server only;
  `<base>`, frames, plugins and form posts are off. API answers have `default-src 'none'`.
* **All pages are now rendered per request**, which the nonce needs. They were static files before.
* **`make console-verify URL=..`** builds this source tree and compares: every script and style file byte by byte, every page and its policy
  except nonce and build id. This works because two builds of the same sources are equal; that was checked on one machine, in two directories.
* **No `integrity` attributes.** Next.js' experimental ones cover about half of the script tags, and page and scripts come from the same
  server, so whoever changes a file can change its hash too.
**Trade-offs:**
* A console server that is taken over can still serve anything; the policy comes from it as well. `console-verify` finds that only when
  somebody runs it, and a server could answer the verifier differently from the owner.
* It works on a production build (`next start`), not on `next dev`, which `make console` starts and which also needs `unsafe-eval`.
* `style-src-attr 'unsafe-inline'` stays for the width of the limit bars.
**Evidence:** `make e2e-console-scripts` 10/10 in a real browser (in CI): the same injected markup runs six kinds of script and reaches another
server without the policy, and does neither with it; all 15 pages work without a refusal; the verifier finds a changed file, an added
script and a weaker policy.

## ADR-060: One container per compute job
**Status:** Accepted (2026-12-23)
**Context:** a job ran in a child process with no keys and with resource limits, but it shared the worker's network and could read its files
(ADR-045). Code that got out of the model runtime could have reached Redis, the node or the machine's other services.
**Decision:**
* **Worker, verifiers and challenger run every job in a new container** (`agentrail_worker/container.py`): no network, read-only, no host
  files except the model, no capabilities, no new privileges, user `nobody`, 1 GiB memory, 32 processes, one CPU. It is removed after one
  answer, and also when the job times out or is cancelled. If the worker dies, the container still ends by itself at the time limit.
* **`*_SANDBOX=container` is the default** and there is no silent fallback: without Docker or the image the service does not start.
  `process` is the old child process, for tests and development.
* **The image is checked at the start:** it is taken by its id, and must give the same answer as our own code for every model. An old image
  would mean wrong receipts, which are slashed.
* **Docker being away is an outage,** not the job's failure (ADR-056): it costs the job none of its attempts.
* **Fixed on the way:** (1) the worker collected all output of a job before checking its size, so a job could fill the worker's memory;
  (2) onnxruntime 1.32 reports usage to Microsoft by default (its `Privacy.md`); `ORT_DISABLE_TELEMETRY=1` is now set before it loads.
**Trade-offs:**
* The worker needs access to Docker, which is as good as root on its host. That protects the host from jobs, not from a worker that was
  taken over. So workers run on a host of their own and not in a container with the Docker socket.
* Containers share the host's kernel: a kernel bug could still let a job out. `*_SANDBOX_RUNTIME=runsc` selects gVisor, but it is not
  installed here, so this was **not tested**.
* Each job costs a container start. The model must be readable by every user of the host.
**Evidence:** `make e2e-sandbox` runs hostile code in place of the model (network, files, environment, memory, fork bomb, endless output, sleep,
cancelled job, killed worker), each against real Docker; `make e2e-compute` and `make e2e-disputes` run with containers.

## ADR-061: The threat model cites only evidence that exists; the chain outranks a stored result
**Status:** Accepted (2026-12-24)
**Context:** completing THREAT_MODEL.md, a check of its evidence column found two tests cited under names that do not exist, seven threats
without a reference anybody could follow, and a "10k concurrency test" that was planned but never run. The gates run for it failed
too: after a restart of the local chain, worker and challenger took records of the day before for the new jobs.
**Decision:**
* **`scripts/tests/test_threat_model.py`** checks every row: complete, numbered without gaps, and each cited test, file and make target exists.
  It cannot tell whether a test really covers the threat; that stays a matter of review.
* **New in the threat model:** whom we trust with what, the contract owner's key (T43), supply chain (T44), flooding (T45), stolen service keys
  (T46), and the list of what must be closed before real money. T5 now names the tests that exist and says that C4 is not measured.
* **Worker: a stored result counts only while the chain has its receipt.** `accept` answered for a known job id from Redis. If a reorg gives the
  id to another job, or a local chain starts over, its buyer got the old answer, and no receipt was sent. Such a record is now dropped
  and the job runs. The buyer was never fooled: it compares with the on-chain receipt and refused.
* **Challenger: one sampling decision per job, not per job id.** The old record also covered a new job with the same id, so a cheater went
  unaudited (`make e2e-disputes` failed on it). The record now holds what was fixed when the job was created. The same job keeps its
  decision, so asking again still does not help a provider (ADR-048).
* **The bundler listens on loopback by default,** like every other service (it was every interface; Compose sets it).
**Trade-offs:**
* If a reorg replaces only the receipt of an audited job, the new receipt is not audited again.
* A record in state `failed` is kept, also when the id now belongs to another job: that buyer reclaims its escrow after the deadline.
**Evidence:** `test_a_result_the_chain_does_not_know_is_not_served` and `test_a_job_that_took_over_an_id_is_audited` failed before the change;
`make e2e-compute` and `make e2e-disputes` pass with such old records planted for the marketplace they deploy.

## ADR-062: A deployment is simulated first and compared with the source afterwards
**Status:** Accepted (2026-12-24)
**Context:** `make deploy` sent transactions at once, knew no marketplace, and nothing told whether the contracts on Base Sepolia are the ones in
this repository. They were not: account and session validator there were older, recovery module and marketplace were missing.
**Decision:**
* **`make deploy` only simulates.** `BROADCAST=1` sends: `Deploy.s.sol`, then the new `DeployMarketplace.s.sol`, then the check below. It refuses with
  uncommitted contract changes or too little test ETH. Deposit and stakes are smaller than before (0.002 ETH together).
* **`make check-deployment`** compares the runtime code of every contract, and of the account implementation behind the factory, with the local
  build, except immutables, which it prints. It needs no block explorer and no API key.
* **The README shows only numbers from CI,** with their date. A missed target (G5) stays visible in the scorecard.
**Trade-offs:**
* The check says nothing about constructor arguments and settings: whoever runs it reads the printed immutables.
* Accounts created by the old factory stay on the old version until their owner upgrades them. The old paymaster keeps its deposit until the
  deployer withdraws it.
* A marketplace without two registered verifiers can decide no challenge: a wrong result stands.
**Evidence:** `scripts/tests/test_check_deployment.py`; on Anvil all eight contracts match, on the old Base Sepolia deployment the check named the four that did
not. Deployed on 2026-12-24, all eight match (`docs/evidence/phase10-base-sepolia-deployment.json`).

**What the gates on the new deployment showed (2026-12-24):**
* The public RPC answered 429 to four of eight simultaneous payments, and the facilitator refused them. `Rpc` (Python) now asks again up to four
  times, within 5 seconds, only after a 429: that request was not processed, so repeating is safe also for sending a transaction. This is no
  replacement for an own RPC when hosting (10c).
* The gate counted every 402 as a refusal, also the one for a request without any payment. The amount, expiry and approval steps now need the
  facilitator's reason.
* Reports of the runs on the old deployment are kept with their date in `docs/evidence/`.

## ADR-063: One gateway in front of the hosted services
**Status:** Accepted (2026-12-24)
**Context:** Most services have no rate limit, and some read a request to its end before they refuse its size (T45). The console runs on another
host (Vercel), so its server must reach the bundler, sponsor, indexer and facilitator over the internet.
**Decision:** One nginx (1.30.9, pinned by digest), `infra/gateway`.
* **An allowlist of paths.** Public: the three routes of the paid API. With the key of the console's server: bundler, sponsor, indexer reads
  and stream, list of payments. All else is 404, also with the key: approvals, metrics, `/verify`, `/settle`, workers, verifiers.
* **Limits:** 5 requests per second and client on the paid API; 50 per second for the console as a whole; 64 KB per request (bundler 256 KB).
* **The key** is 64 hex characters; nginx does not start without one, because an empty key would match a request that sends none. The console
  sends it only to the origin in `AGENTRAIL_GATEWAY_URL`, never to the RPC provider. Services do not see it, and the log has no headers.
**Trade-offs:**
* The gateway sees only the console's server, not its visitors: a limit per visitor has to be set at Vercel.
* TLS ends in front of the gateway. Whoever does that must pass on the client's address, or all clients share one allowance.
* Approvals stay local for now: no hosted agent needs them.
**Evidence:** `make e2e-gateway` (18 checks against the real container), `apps/web/test/gateway.test.ts`.

## ADR-064: The hosted services are one Compose project on one machine
**Status:** Accepted (2026-12-24)
**Context:** `docker-compose.yml` is for development: Anvil, public keys, mounted sources, a port for every service.
**Decision:** `infra/hosting/compose.yml`, Base Sepolia only, with its own project name and volumes: Postgres, Redis, facilitator, paid API,
indexer, sponsor, Alto as the bundler (ours runs on Anvil only, ADR-034) and the gateway (ADR-063).
* Only the gateway has a port, on loopback. Postgres and Redis are on a network without a way out.
* Our services run from images, without root, on a read-only file system and without capabilities.
* `scripts/hosting-env.sh` writes the settings from `.env` and `deployments/84532.json`; each service gets only its own secrets.
* The sponsor pays for at most 100 operations a day per sender unless set otherwise.
**What the first run against Base Sepolia showed:**
* The indexer could not start: it read block 0 to recognise the chain, and public nodes no longer have it. On a public chain it now uses the
  start block of the deployment. On Anvil, which can restart, it is still block 0.
* The Alto image starts through `pnpm`, which prints its command line, and the executor and utility keys were on it. They reached only a local
  log, which was deleted. Alto is now started directly, with its keys as environment variables.
**Trade-offs:**
* One machine: if it fails, everything hosted is down.
* The facilitator shares the bundler's utility key unless `BASE_SEPOLIA_FACILITATOR_KEY` is set. Set it for hosting: two senders on one key can
  collide on a nonce. `scripts/testnet-keys.sh` creates it; it needs a little test ETH.
* Not included yet: compute worker, verifiers, challenger (they need Docker for the sandbox), TLS, alerts.
**Evidence:** `make gate-hosting` (9 checks), `test_a_public_node_without_the_first_blocks`.

## ADR-065: Hosting without a budget
**Status:** Accepted (2026-12-24)
**Context:** The user decided that the project may not cost anything: no rented server, domain, paid RPC or benchmark machine.
**Decision:**
* The services of ADR-064 run on the developer's laptop. Tailscale Funnel (free Personal plan) gives them a fixed HTTPS address and ends TLS.
* The console runs on Vercel's Hobby plan (`apps/web/vercel.json`), which is for non-commercial use, at
  `https://agentrail-console.vercel.app`. Passkeys belong to that address: moving it means new passkeys.
* The public RPC of Base Sepolia stays. `scripts/hosting.sh` does everything; being public is a separate step (`make hosting-open`).
* The gateway takes the client's address from the last entry of `X-Forwarded-For`, which the TLS proxy writes. Its port is on loopback only.
* `AGENTRAIL_DEPLOYMENT` may hold the deployment JSON itself: a server on Vercel has no such file.
**Trade-offs:**
* Online only while the laptop is on. The console then says that its services cannot be reached.
* The free RPC serves 200 blocks of logs per request, so after a restart the bundler finds receipts of the last 6 minutes only.
* After a pause the indexer has to catch up: about 50 blocks per second were measured on the laptop, against one new block every 2 seconds.
* Vercel ends a live stream after 5 minutes; the page reconnects and continues after its last event.
* Approvals stay off in the hosted console (ADR-063), and the demo mode is for Anvil only (ADR-053).
* Latency and load numbers that need the benchmark machine stay "not yet measured".
**Evidence:** `make e2e-gateway`, `apps/web/test/owner.test.ts`; the production console was run locally against the services.

## ADR-066: The hosted compute services run beside the Compose project
**Status:** Accepted (2026-12-24)
**Context:** Worker, verifiers and challenger start a container per job (ADR-060). Inside a container they would need the Docker socket.
**Decision:** `scripts/hosting-compute.sh` runs them as systemd user services on the same machine.
* `install` copies code, models and settings out of the repository, so switching branches does not change what runs. Each service gets a
  settings file with only its own keys, readable by the user only.
* The provider's stake, its signer, the relayer's gas and the challenger's bond money are four separate keys. The services do not get the
  provider's key.
* All listen on loopback, and the gateway does not lead to them: for now the buyers are agents on the same machine.
* The settings are small on purpose: 10 test USDC stake (the minimum), 0.05 per job, bonds of at most 0.5, polling every 10 seconds.
**Trade-offs:**
* One person runs the provider, the verifiers and the challenger. That shows the mechanism, not independence.
* Access to Docker is as good as root on this machine (ADR-060).
* If the laptop is off for longer than a job's challenge window, nobody audits that job.
**Evidence:** `make gate-compute-hosting`: the same script on a private fork of Base Sepolia, an honest job paid, a cheating worker slashed.

## ADR-067: Buying compute jobs is one permission in the console
**Status:** Accepted (2026-12-24)
**Context:** An agent buys a job with a transfer to the marketplace and `createJob` in one operation (ADR-044), so its key needs the marketplace as
a payee and `createJob` as an allowed call. The console could grant payees only.
**Decision:** The key form has one box, "May buy compute jobs". It adds both halves, and unticking it removes both.
* The marketplace comes from the deployment (`marketplace`, optional). Without one there is no box.
* The marketplace is refused in the list of payees: money sent there without a job can be used by the next caller.
* The review says it from the decoded operation, with the marketplace's full address, and "No" if only one half is there.
* Other allowed calls stay out of the form and are kept when a key is edited.
**Trade-offs:** The contract does not know that the two belong together: an agent can still transfer to the marketplace without a job and lose that
money, within its limits.
**Evidence:** `apps/web/test/owner.test.ts`; `make e2e-console-owner` (`compute_jobs_allowed_only_while_ticked`): refused before, accepted by the
account while ticked, refused after. Real purchases with such a key: `make e2e-compute`.
