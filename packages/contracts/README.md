# AgentRail contracts

Foundry project (solc 0.8.28, via_ir, cancun). Profiles: `local` (short fuzz), `ci` (>=10k fuzz, >=1k x 50 invariants),
`coverage`, `gas-osaka` (P-256 precompile, measurement only).

| Contract | Role |
|---|---|
| `src/core/AgentAccount.sol` | ERC-4337 v0.7 / ERC-7579 / ERC-1271 account (UUPS proxy impl), admin isolation, kill switch |
| `src/core/AgentAccountFactory.sol` | CREATE2 factory, owner-bound salt, staked |
| `src/modules/PasskeyValidator.sol` | owner validator (WebAuthn P-256) |
| `src/modules/SessionKeyValidator.sol` | scoped agent session keys (caps, allowlists, rolling 24h window) |
| `src/modules/SpendGuardHook.sol` | account-wide rolling outflow cap |
| `src/paymaster/AgentPaymaster.sol` | SPONSORED and TOKEN (USDC) gas, sponsor-signed (ADR-030) |

Deploy: `script/Deploy.s.sol` (Anvil 31337 via `make up-gasless`, Base Sepolia 84532 via `make deploy` / `make gate-phase3`;
any other chain reverts). Addresses land in `deployments/<chainId>.json` (Base Sepolia committed, local ignored).
