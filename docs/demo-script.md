# Demo script (outline; final timing in Phase 10)

The 10-step story the product must support, each backed by real Anvil or Base Sepolia transactions:
1. Create a passkey wallet (no seed phrase, no extension); counterfactual address appears; gasless deploy with live step tracker.
2. Set a policy: $5/day, max $1 per payment, two allowlisted services, expiry.
3. Launch the Research Agent.
4. Agent hits a paid API, gets a 402, pays, and the live feed updates (packet inspector, latency breakdown, explorer link).
5. Agent tries a non-allowlisted payee: BLOCKED, with the deciding layer shown.
6. Prompt injection inside a fetched page: the agent refuses to change payee or amount.
7. Agent buys inference; the signed receipt appears.
8. Cheating worker is challenged and slashed live.
9. Kill switch freezes the agent instantly (on-chain ops and off-chain x402 signatures).
10. Dashboards and audit log.
