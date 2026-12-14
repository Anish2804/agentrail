# @agentrail/sdk

TypeScript SDK on viem 2.58.13 (EntryPoint v0.7).

| Module | What |
|---|---|
| `units` | integer-only `parseUnits` / `formatUnits` (bigint) |
| `account` | counterfactual address (factory `getAddress`), `createAccount` factoryData |
| `erc7579` | single / batch execution encoding, `execute`, session callData (`executeUserOp` prefix, ADR-026) |
| `userop` | userOpHash, packed gas fields, `maxCost` |
| `session` | session grant encoding (install / enable / revoke), session-key UserOp signature |
| `passkey` | PasskeyValidator signature encoding (OZ WebAuthn flat layout, low-s), init data, base64url |
| `paymaster` | AgentPaymaster `paymasterData` encode/decode, EIP-712 sponsorship typed data, `tokenCost` |
| `generated/abis` | contract ABIs generated from the forge build (`make abis`; drift fails lint) |

Hashes are cross-checked against the contracts: `packages/contracts/test/vectors/sdk_hashes.json` (ADR-033).
