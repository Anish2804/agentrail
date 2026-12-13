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

## ADR-010: Assumption: Base Sepolia USDC supports the `bytes` signature variant of `transferWithAuthorization`
**Status:** Assumption, verify in Phase 2
**Known:** FiatToken v2.2 (Nov 2023) added `transferWithAuthorization(..., bytes signature)` with ERC-1271 support (ERC-7598). Base Sepolia USDC
returns EIP-712 domain `version()` = "2", which does not identify the implementation.
**Verification plan:** Phase 2: `eth_call` the bytes-variant selector against Base Sepolia USDC with a 1271 test account, and read the
implementation via its proxy.
**Fallback:** If unsupported, use the x402 `permit2` transfer method (Permit2 + `x402ExactPermit2Proxy`, which supports 1271 signers).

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

## ADR-016: Proposed: P-256 Solidity fallback library
**Status:** Proposed, decide in Phase 1
**Options:** Solady `P256` (pinned v0.1.27; uses precompile, falls back to a verifier contract); daimo `p256-verifier`; FCL (FreshCryptoLib).
**Plan:** Phase 1 compares audited status, gas and how the fallback is reached (library vs external verifier address) on Anvil. The choice
and the gas numbers for both paths go here.

## ADR-017: Open: what "confirmed" means for x402 settlement latency
**Status:** Open, decide in Phase 4
**Context:** Base blocks are 2 s apart; a p95 < 2.5 s end-to-end target is only plausible with Flashblocks pre-confirmations.
**Plan:** Measure and publish both "pre-confirmation receipt" and "included in canonical block" latency, and state clearly which one
backs each number.
