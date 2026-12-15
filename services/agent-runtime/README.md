# agent-runtime

AgentRail agent runtime (Phase 5a, ADR-039): an LLM agent that pays for HTTP resources over x402 from an AgentRail
smart account, holding only a scoped session key.

```bash
export AGENT_KEYSTORE_PASSWORD=...                     # >= 12 characters
uv run agentrail-agent keystore new --out agent.json   # prints the session key's address; install it as a session
uv run agentrail-agent run --mandate mandate.json --keystore agent.json --rpc http://127.0.0.1:18545 \
  --task "Report the chain's latest block" --budget 5000                 # Claude (claude-opus-5-5)
uv run agentrail-agent run ... --script steps.json                       # scripted model: no API, no cost
```

`mandate.json` (amounts in USDC base units): `chain_id`, `account`, `signer`, `validator`, `asset`,
`max_per_payment`, `daily_limit`, `max_payments_per_day`, `approval_above` (or null), `pay_to` (list), `hosts`
(list of `host[:port]`), `expires_at`. It must be stricter than the on-chain session or the agent will not start.

Claude credentials: `ant auth login` (or set `ANTHROPIC_API_KEY`). Gate: `make e2e-agent`.
