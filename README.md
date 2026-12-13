# AgentRail

[![contracts-ci](https://github.com/Anish2804/agentrail/actions/workflows/contracts-ci.yml/badge.svg)](https://github.com/Anish2804/agentrail/actions/workflows/contracts-ci.yml)
[![services-ci](https://github.com/Anish2804/agentrail/actions/workflows/services-ci.yml/badge.svg)](https://github.com/Anish2804/agentrail/actions/workflows/services-ci.yml)
[![web-ci](https://github.com/Anish2804/agentrail/actions/workflows/web-ci.yml/badge.svg)](https://github.com/Anish2804/agentrail/actions/workflows/web-ci.yml)
[![e2e](https://github.com/Anish2804/agentrail/actions/workflows/e2e.yml/badge.svg)](https://github.com/Anish2804/agentrail/actions/workflows/e2e.yml)
[![security](https://github.com/Anish2804/agentrail/actions/workflows/security.yml/badge.svg)](https://github.com/Anish2804/agentrail/actions/workflows/security.yml)

**Non-custodial payment rails for autonomous AI agents.** Agents hold funds in ERC-4337 / ERC-7579 smart accounts
under on-chain guardrails (session keys, spend caps, allowlists, kill switch). They pay per API call over HTTP with
x402 and buy AI inference from a staked compute marketplace with escrow, signed receipts and attested slashing.
Testnet only (Base Sepolia + local Anvil).

> **Status: Phase 0 (foundation) complete. No product features exist yet.** Everything below marked _planned_
> is not built. This README only claims what is built and tested.

## What works today
- Reproducible toolchain: pinned Foundry / solc / OpenZeppelin / EntryPoint v0.7, pnpm + TypeScript strict, uv + mypy strict.
- `make up`: local stack (Anvil with the P-256 precompile, Postgres, Redis) with health checks and a smoke test.
- Design system foundation: tokens with a CI-enforced WCAG contrast gate.
- CI: contracts, services, web, e2e (fresh-clone stack), security scans.

## Planned (see [docs/PLAN.md](docs/PLAN.md))
Smart account + passkey validator (Phase 1) · session-key guardrails + kill switch (2) · paymaster + own bundler (3) ·
x402 facilitator (4) · agent runtime + red-team suite (5) · compute marketplace (6) · disputes and slashing (7) ·
console (8) · hardening (9) · release (10).

## Quickstart
Prerequisites: Docker Engine + Compose v2, Foundry v1.10.1, Node 22 + pnpm 12.29, uv 0.13.

```bash
git clone --recurse-submodules https://github.com/Anish2804/agentrail.git && cd agentrail
make bootstrap   # pinned deps
make up          # lite stack + smoke test
make test        # forge + vitest + pytest
make lint
```

## Docs
[CLAUDE.md](CLAUDE.md) (engineering guide) · [ARCHITECTURE.md](ARCHITECTURE.md) · [THREAT_MODEL.md](THREAT_MODEL.md) ·
[docs/DECISIONS.md](docs/DECISIONS.md) · [docs/SCORECARD.md](docs/SCORECARD.md) · [docs/design/DESIGN_SYSTEM.md](docs/design/DESIGN_SYSTEM.md)

## By the numbers
Nothing published yet. Public numbers come only from CI or the dedicated benchmark machine; see
[docs/SCORECARD.md](docs/SCORECARD.md) and [docs/BENCHMARK_PLAN.md](docs/BENCHMARK_PLAN.md).

## Limitations
Testnet only, unaudited, not for real funds. Trust assumptions (verifier attestations for compute disputes, facilitator
operator) will be documented as each component lands.

License: MIT
