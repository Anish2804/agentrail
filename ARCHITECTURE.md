# Architecture

Status: **target design**. Components are added phase by phase. Sequence diagrams (userOp, x402, compute, dispute) are written as each flow is
implemented, so they describe real code.

Detailed overview: [docs/diagrams/architecture.mmd](docs/diagrams/architecture.mmd).

```mermaid
flowchart LR
  Owner[Owner passkey] --> Account[AgentAccount 4337 v0.7 + 7579 + 1271]
  Agent[Agent runtime, session key only] --> Bundler --> EntryPoint[EntryPoint v0.7] --> Account
  Account --- Passkey[PasskeyValidator] & Session[SessionKeyPolicyValidator] & Hook[SpendGuardHook]
  EntryPoint --> Paymaster[AgentPaymaster]
  Agent -->|pm_getPaymasterData ERC-7677| Sponsor[Sponsor RPC] -.signs sponsorship.-> Paymaster
  Agent -->|402 -> PAYMENT-SIGNATURE| Facilitator[x402 facilitator] --> USDC
  USDC -->|isValidSignature| Account
  Agent --> Scheduler --> Workers --> Marketplace[ComputeMarketplace]
```

## Gasless UserOp flow (Phase 3, implemented)
1. Client builds the op (SDK), asks the sponsor for stub paymaster data, has the bundler estimate gas, adds margins.
2. Sponsor checks the op (AgentRail sender, rate limits, cooldown, per-op cost cap, pause, for agent ops the session-window
   mirror, T10) and signs an EIP-712 sponsorship over the whole op (ADR-030/031).
3. The account key (owner passkey or agent session key) signs the userOpHash, which covers the sponsorship.
4. Bundler (Alto in 3a, own bundler in 3b) -> EntryPoint v0.7 -> `AgentPaymaster.validatePaymasterUserOp` -> account
   validation -> execution (session guard, hook) -> postOp (TOKEN mode: refund unused USDC).

## Defense in depth
Policy is checked (1) by the agent's local mandate before signing, (2) by the backend policy engine, and (3) on-chain, which is the real security
boundary. The kill switch also invalidates off-chain x402 signatures: `isValidSignature` returns `0xffffffff` while paused or for a revoked or expired key.

## Key constraints (see docs/DECISIONS.md)
- ERC-7562 validation rules: time bounds via `validationData`; rolling windows enforced at execution (ADR-008).
- ERC-1271 x402 signatures carry the typed-data preimage so policy can be enforced (ADR-009).
- Compute: a signed receipt proves authenticity, not correctness. Disputes rely on M-of-N verifier attestations under deterministic settings
  (testnet trust assumption). TEE/zkML is future work.
