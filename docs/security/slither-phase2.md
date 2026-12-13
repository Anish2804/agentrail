# Slither triage: Phase 2

Tool: slither-analyzer 0.11.6, solc 0.8.28, forge 1.10.1. Date: 2026-12-13. Command: `make slither` (`--fail-medium`).
New code: `SessionKeyValidator`, `SpendGuardHook`, `ExecuteCallLib`, `RollingWindow`, `AgentAccount.executeUserOp`.

## Result

| Impact | Found | Fixed | Suppressed (justified) | Open |
|---|---|---|---|---|
| High | 0 | 0 | 0 | 0 |
| Medium | 4 | 0 | 4 | **0** |
| Low | 9 | 0 | 0 | 9 (accepted) |
| Informational | 7 | 0 | 0 | 7 (accepted) |

## Medium (suppressed, line-scoped, reason next to the code)

| ID | Finding | Why it is safe |
|---|---|---|
| S2-1 | `reentrancy-no-eth` in `AgentAccount.executeUserOp`: storage read after hook `preCheck` / execution guard. | Same argument as S1-1b: `onlyEntryPoint`, and `EntryPoint.handleOps` is `nonReentrant`, so the hook or guard cannot re-enter any account entrypoint. Both are owner-installed modules. |
| S2-2 | `unused-return` on `ECDSA.tryRecoverCalldata` (x2). | The third value is OZ's diagnostic error argument; `err` and `recovered` decide. |
| S2-3 | `unused-return` on `ExecuteCallLib.tryDecode` in `_isCallAllowed`. | Only well-formedness is needed there; the validator and `executeUserOp` decode the same bytes with the same function. |

## Low (accepted)

| Finding | Why accepted |
|---|---|
| `calls-loop` (2) in `SpendGuardHook` balance reads | Bounded to 8 assets set by the owner; a reverting token only blocks executions until the owner removes it (uninstall bypasses the hook). |
| `timestamp` in `SessionKeyValidator.onExecuteUserOp` / `isValidSignatureWithSender` | Intended: execution phase and ERC-1271 (not ERC-4337 validation), where session windows must be checked live (ADR-008). |
| `timestamp` in `MockUSDC` | ERC-3009 window (test mock). |
| `reentrancy-events` (4) | Unchanged from Phase 1 (ERC-7579 order). |

## Informational (accepted)

`assembly`, `low-level-calls` (Phase 1), `naming-convention` and `missing-inheritance` around `DOMAIN_SEPARATOR()` (the
standard EIP-2612/FiatToken name; MockUSDC need not inherit the validator's local interface).

No audit has been performed. Slither is a static analyzer, not an audit.
