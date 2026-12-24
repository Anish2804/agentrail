# AgentRail

[![contracts-ci](https://github.com/Anish2804/agentrail/actions/workflows/contracts-ci.yml/badge.svg)](https://github.com/Anish2804/agentrail/actions/workflows/contracts-ci.yml)
[![services-ci](https://github.com/Anish2804/agentrail/actions/workflows/services-ci.yml/badge.svg)](https://github.com/Anish2804/agentrail/actions/workflows/services-ci.yml)
[![web-ci](https://github.com/Anish2804/agentrail/actions/workflows/web-ci.yml/badge.svg)](https://github.com/Anish2804/agentrail/actions/workflows/web-ci.yml)
[![e2e](https://github.com/Anish2804/agentrail/actions/workflows/e2e.yml/badge.svg)](https://github.com/Anish2804/agentrail/actions/workflows/e2e.yml)
[![security](https://github.com/Anish2804/agentrail/actions/workflows/security.yml/badge.svg)](https://github.com/Anish2804/agentrail/actions/workflows/security.yml)

**Give an AI agent money to spend, without giving it your wallet.**

AgentRail is open-source payment infrastructure for AI agents. You own an account with a passkey, you give an agent a key with strict limits, and
a smart contract enforces those limits. The agent can then pay for APIs and compute by itself. It runs on Base Sepolia, a test network: test money only.

## The problem
AI agents are starting to buy things on their own: data, API calls, computing power. To pay, an agent needs access to money, and the usual ways are
risky:
- **Give it your private key:** a bug, a stolen key or a malicious web page that tricks the agent can empty the wallet.
- **Approve every payment yourself:** safe, but then the agent is no longer autonomous.
- **Leave the money with a company:** you have to trust it with your funds.

## The idea
The limits live in the blockchain account, not in the agent. Even if an agent is tricked, or its key is stolen, the contract refuses what you did
not allow. For each agent you decide:
- how much it may spend per payment and per day, and how many payments it may make
- whom it may pay
- when its key expires
- whether it may pay for APIs and buy compute jobs

You can change or revoke a key at any time, and one **kill switch** stops all agent keys at once.

## How it works

```mermaid
flowchart LR
  Owner["You<br/>(passkey)"] -->|"set limits, pause"| Account["Smart account<br/>holds the money, checks every limit"]
  Agent["AI agent<br/>(limited key)"] -->|"asks to pay"| Account
  Account -->|"x402 payment"| API["Paid API"]
  Account -->|"payment held in escrow"| Market["Compute marketplace"]
  Market --> Worker["Worker runs the job"]
  Challenger["Challenger and verifiers"] -->|"check results"| Market
```

1. **Create an account.** Your fingerprint, face or PIN creates a passkey. It owns the account; there is no seed phrase. A sponsor pays the network fee.
2. **Give an agent a key.** You choose the limits, read a summary of exactly what will change, and sign it with the passkey. Nothing changes before you sign.
3. **The agent pays for an API.** The API answers "402 Payment Required" with a price. The agent checks its own rules and signs, the account checks the
   on-chain limits, the payment settles in USDC, and the API returns the data. This is the open x402 protocol.
4. **The agent buys compute.** The payment waits in escrow while a worker runs the job in an isolated container and signs a receipt for the result.
5. **Results can be challenged.** A challenger runs jobs again. If a result is wrong and the verifiers agree, the worker loses its deposit for that job and the
   buyer gets the money back. Otherwise the worker is paid after the challenge period.
6. **You watch everything.** The console shows accounts, limits, payments and jobs, read from the blockchain.

### An example
An agent may spend 0.05 USDC per payment and 0.20 per day, and pay one API only. A malicious page tells it to send 10 USDC to an attacker. Its own rules
refuse. If the attacker steals the key and skips those rules, the smart contract refuses too. The most a thief can do is what you had allowed.

### The parts
| Part | What it does | Where |
|---|---|---|
| Smart contracts | accounts, agent keys, spending limits, recovery, marketplace (ERC-4337 / ERC-7579) | `packages/contracts` |
| SDK | TypeScript library for accounts, keys and payments | `packages/sdk` |
| Bundler and sponsor | send account operations to the chain and pay the network fee | `packages/bundler` |
| Agent runtime | the agent: its rules, budget and tools (Python) | `services/agent-runtime` |
| x402 facilitator and paid API | check and settle API payments; an example of a paid API | `services/x402-facilitator`, `services/api` |
| Compute worker, verifiers, challenger | run jobs, run them again, dispute wrong results | `services/compute-worker`, `services/compute-verifier` |
| Indexer | turns blockchain events into data for the console | `services/indexer` |
| Console | the website for owners (Next.js) | `apps/web` |

> **Status: everything planned is built and runs on Base Sepolia, except LLM serving on a GPU (Phase 6) and the latency and load numbers (Phase 10), which need paid hardware.** Unaudited, testnet only. This
> README only claims what is built and tested; open items are in [docs/PLAN.md](docs/PLAN.md).

## Live on Base Sepolia
**Console: https://agentrail-console.vercel.app** (test money only). Create an account with a passkey, give an agent a key with limits, pause it.
On 2026-12-24 an agent holding such a key paid for an [API call](https://sepolia.basescan.org/tx/0x75d323fc857827cfdc0c84a31ebd40ff39680b228635c49ae58ba5bcf13913b3) and
[bought a compute job](https://sepolia.basescan.org/tx/0x9a07beb2bafbc80bbd65f049dc136e46eeaae37026e181a1c66ab67a99f15fa4). It followed a fixed script, not an LLM.
The services run on one laptop, so the site shows no data while that is off. The attack arena, the compute theater and the guided demo work on the local chain only.

## What works today
- **Smart accounts:** ERC-4337 v0.7 / ERC-7579 accounts owned by a passkey, with agent session keys, rolling spend caps,
  allowlists and a kill switch, enforced on-chain (`make e2e`).
- **Gasless:** a paymaster (sponsored or paid in USDC) and an own ERC-7562 bundler for local use; run on Base Sepolia.
- **x402 payments:** facilitator, paid API and clients for ERC-3009 and Permit2 (`make e2e-x402`); run on Base Sepolia.
- **Agents:** a runtime that pays only within its mandate, hires other agents, and asks its owner for passkey approval above
  a limit, with a red-team suite (`make redteam`). Tested with scripted and mock models, not yet with a real LLM.
- **Compute marketplace:** staked providers, escrow, signed receipts, sandboxed ONNX inference, and slashing by a verifier
  quorum (`make e2e-compute`, `make e2e-disputes`). Live with one provider, two verifiers and a challenger, all run by us; the model is a small untrained
  test model. LLM serving on a GPU is not built.
- **Failure handling:** outages, killed services, a stalled chain and a reorg lose no payment and no job (`make chaos`, local);
  see the [runbooks](docs/RUNBOOKS.md).
- **Console and indexer:** live activity, accounts, jobs, providers and payments, following chain reorganizations
  (`make e2e-console-data`). Owners create an account, set limits, manage
  agent keys and use the kill switch with a passkey (`make e2e-console-owner`). A guided demo lets
  you steal an agent's key and catch a cheating provider (`make e2e-console-demo`, local chain).

## Planned
Latency and load numbers, once there is a machine to measure them on. LLM serving on a GPU. The contracts are
[on Base Sepolia](packages/contracts/deployments/84532.json) since 2026-12-24 and equal this code (`make check-deployment`, source on Basescan); the
gasless and x402 gates passed on them the same day ([evidence](docs/evidence)).

## Quickstart
Prerequisites: Docker Engine + Compose v2, Foundry v1.10.1, Node 22 + pnpm 12.29, uv 0.13.

```bash
git clone --recurse-submodules https://github.com/Anish2804/agentrail.git && cd agentrail
make bootstrap   # pinned deps
make up          # lite stack + smoke test
make test        # forge + vitest + pytest
make lint
```

For the guided demo: `make up`, `make up-gasless`, `make demo-up`, then `make console` and open
http://localhost:13000/demo (stop it with `make demo-down`).

To see the console with a demo account: `make up`, `make up-gasless`, `make up-indexer`, `make console-up`, then `make console` and open
http://localhost:13000.

## Docs
[CLAUDE.md](CLAUDE.md) (engineering guide) · [docs/RENEWALS.md](docs/RENEWALS.md) (what expires and when) · [ARCHITECTURE.md](ARCHITECTURE.md) · [THREAT_MODEL.md](THREAT_MODEL.md) ·
[docs/DECISIONS.md](docs/DECISIONS.md) · [docs/SCORECARD.md](docs/SCORECARD.md) · [docs/design/DESIGN_SYSTEM.md](docs/design/DESIGN_SYSTEM.md)

## By the numbers
Measured in CI on the date shown, not on a laptop. Latency and throughput are not measured yet; all metrics, also the missed
and the missing ones, are in [docs/SCORECARD.md](docs/SCORECARD.md).

| What | Result | Measured |
|---|---|---|
| Attacks on an agent's money (108 red-team cases, 33 of them with the stolen session key) | 0 got past the on-chain limits | 2026-12-15 |
| Mutation testing of the guardrail contracts | 355 of 355 injected faults caught | 2026-12-23 |
| Line coverage of all contracts | 99.26% | 2026-12-13 |
| Marketplace solvency, 50,000 random calls with disputes | 0 violations | 2026-12-22 |
| Payments and jobs lost through 7 outages, kills and a reorg | 0 of 11 and 0 of 11 | 2026-12-23 |
| Cheating providers slashed when every job is checked | 102 of 102; at 10% sampling 14 of 91 | 2026-12-22 |
| Honest jobs slashed | 0 of 207 | 2026-12-22 |
| Gas saved on passkey signatures by the P-256 precompile | 94.1% | 2026-12-13 |

## Limitations
Testnet only, unaudited, not for real funds. API payments over x402 have their own daily budget per key, on top of the key's
normal daily limit; the console shows both before you sign. Trust assumptions (the verifier quorum in compute disputes, the facilitator operator, the RPC
endpoint) are in [THREAT_MODEL.md](THREAT_MODEL.md).

License: MIT
