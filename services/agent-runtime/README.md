# agent-runtime

AgentRail agents (Phase 5, ADR-039 / ADR-040): LLM agents that pay for HTTP resources and for each other's work over
x402 from AgentRail smart accounts, each holding only its own scoped session key.

```bash
export AGENT_KEYSTORE_PASSWORD=...                     # >= 12 characters
uv run agentrail-agent keystore new --out agent.json   # prints the session key's address; install it as a session

# research agent (default profile): fetches and pays for resources
uv run agentrail-agent run --mandate mandate.json --keystore agent.json --rpc http://127.0.0.1:18545 \
  --task "Report the chain's latest block" --budget 5000 --ledger spend.json
# sell the research agent's work (paid into its own account): POST /v1/task, GET /v1/card
uv run agentrail-agent serve --mandate research.json --keystore research-key.json --rpc ... \
  --name research --description "Fetches paid data" --price 3000 --job-budget 2000 \
  --public-url http://127.0.0.1:18010 --facilitator-url http://127.0.0.1:18402 --redis-url redis://127.0.0.1:16380/0
# orchestrator: hires peers by name (peers.json: [{"name", "url", "description"}])
uv run agentrail-agent run --profile orchestrator --peers peers.json --mandate orch.json --keystore orch-key.json ...
# resolve payments whose outcome was never observed (also done at every start)
uv run agentrail-agent reconcile --mandate mandate.json --keystore agent.json --rpc ... --ledger spend.json
```

Payments above the mandate's `approval_above` need an operator: add `--approvals-redis redis://127.0.0.1:16380/0`
(and `--approval-timeout`, seconds); the operator answers on the API (`GET /v1/approvals`, `POST /v1/approvals/{id}`
with `{"approved", "intentHash"}`, bearer `API_OPERATOR_TOKEN`). Without it such payments are denied.
With `"approval_by": "owner"` in the mandate, an approval also needs the account owner's passkey signature
(`"signature"`, built with the SDK's `ownerApprovalChallenge` / `ownerApprovalSignature`), which the account itself
must accept through ERC-1271 (ADR-042).

Add `--script steps.json` to any of these to replace the LLM with scripted steps (no API, no cost); without it the
agent uses Claude (`claude-opus-5-5`; sign in with `ant auth login`, or set `ANTHROPIC_API_KEY`).

`mandate.json` (amounts in USDC base units): `chain_id`, `account`, `signer`, `validator`, `asset`,
`max_per_payment`, `daily_limit`, `max_payments_per_day`, `approval_above` (or null), `pay_to` (list), `hosts`
(list of `host[:port]`), `expires_at`, optional `risk` (`max_payments_per_minute`, `new_payee_max`,
`price_jump_factor`, `max_unknown`; null turns a rule off). It must be stricter than the on-chain session or the agent
will not start.

Gates: `make e2e-agent` (5a), `make e2e-agents` (5b, agent-to-agent), `make redteam`.
