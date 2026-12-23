# Security Policy

AgentRail is **unaudited testnet software**. Do not use it with real funds or on mainnet.

## Reporting a vulnerability
Please report privately using GitHub's "Report a vulnerability" (Security Advisories) on this repository. Do not open public issues for
vulnerabilities. Expect an acknowledgement within 72 hours.

## Scope
Contracts in `packages/contracts/src`, services in `services/`, SDK and bundler in `packages/`. Third-party libraries are out of scope
(report upstream).

## Practices
Secrets never committed (gitleaks in CI); only public Anvil keys in `.env.example`; agents only hold scoped session keys; static analysis
(Slither), mutation testing of the guardrail contracts and dependency audits in CI. See THREAT_MODEL.md.
