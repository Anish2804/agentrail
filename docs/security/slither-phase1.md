# Slither triage: Phase 1

Tool: slither-analyzer 0.11.6 (`uv tool install slither-analyzer==0.11.6`), solc 0.8.28, forge 1.10.1. Date: 2026-12-13.
Command: `make slither` (= `slither . --filter-paths "lib/|test/|script/" --exclude-dependencies --fail-medium` in `packages/contracts`).
CI runs the same command and fails on any medium or high finding.

## Result

| Impact | Before triage | Fixed in code | Suppressed (justified below) | Open |
|---|---|---|---|---|
| High | 0 | 0 | 0 | 0 |
| Medium | 5 | 1 | 4 | **0** |
| Low | 6 | 1 | 0 | 5 (accepted) |
| Informational | 5 | 0 | 0 | 5 (accepted) |

## Medium

| ID | Finding | Resolution |
|---|---|---|
| S1-1a | `reentrancy-no-eth` in `executeFromExecutor`: hook `preCheck` ran before the "is caller an installed executor" check. | **Fixed.** Authorization moved into `onlyInstalledExecutor`, ordered before `whenNotPaused` and the hook, so an unauthorized caller can never trigger hook side effects. Test: `test_executeFromExecutor_unauthorizedCaller_neverTouchesHook`. |
| S1-1b | `reentrancy-no-eth` in `installModule` / `configureModule`: state written after hook `preCheck` / module call. | **Suppressed (false positive for this design).** The ERC-7579 hook must run before effects (that is what `preCheck` is for). Both functions are `onlyEntryPoint`; `EntryPoint.handleOps` is `nonReentrant`, so a hook or module cannot re-enter any `onlyEntryPoint` function. `executeFromExecutor` is reachable only by an owner-installed executor. |
| S1-2 | `unused-return` on `ERC7579Utils.decodeMode` / `decodeSingle` destructuring. | **Suppressed.** Intentional partial destructuring: the mode was fully validated by `supportsExecutionMode` (selector, payload and unused bytes must be zero) and only the target is needed for the admin-isolation check. |

## Low

`missing-zero-check` on the factory constructor: **fixed** (`ZeroAddress` error, test `test_constructor_rejectsZeroAddresses`); no longer reported.

Accepted:

| Finding | Why accepted |
|---|---|
| `reentrancy-events` (4) in install/uninstall/configure | Events after module callbacks are the ERC-7579 order ("MUST call onInstall ... emit"). Same reentrancy argument as S1-1b. |
| `timestamp` in `MockUSDC` | ERC-3009 validity window, which by spec compares against `block.timestamp`. Test-only mock; mirrors Circle FiatToken. |

## Informational (accepted)

`assembly` (prefund call, revert bubbling, ERC-7201 slot), `low-level-calls` (`configureModule` bubbling), `naming-convention`
(`DOMAIN_SEPARATOR`, standard EIP-2612 name). All deliberate and reviewed.

No audit has been performed. Slither is a static analyzer, not an audit.

## Phase 9a (RecoveryExecutor, 2026-12-22)

`incorrect-equality` (3) and `uninitialized-local` (2) in `RecoveryExecutor`: **fixed in code**. New low finding, accepted: `missing-zero-check`
on `AgentAccount.recoveryModule`; the factory rejects a zero module, and with a zero one nobody could call `recoverOwner`.
