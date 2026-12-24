# Demo script

About five minutes, on the local chain. Every step is a real transaction on Anvil; nothing is mocked except the LLM, which follows a script.

**Before:** `make up && make up-gasless && make demo-up`, then `make console`. Open http://localhost:13000/demo in a browser with passkeys.
Rehearse with `make e2e-console-demo`, which clicks through the same story. **After:** `make demo-down`.

| # | Show | Say |
|---|---|---|
| 1 | Start: create an account with a passkey, fund it | No seed phrase. The account is a contract; the passkey is its owner |
| 2 | Policy: daily limit, limit per payment, allowed payees, expiry | These limits are enforced on-chain, not by the agent |
| 3 | Arena: use the stolen agent key; pay the allowed shop | A thief can do what the agent may do, and no more |
| 4 | Arena: pay the attacker, go over the limits, change the policy | Refused on-chain. The attacker's balance stays 0 |
| 5 | Kill switch, then the allowed payment again | One signature stops the key, for on-chain payments and x402 signatures |
| 6 | Theater: buy a job from the honest provider | Money waits in escrow until the receipt can no longer be challenged |
| 7 | Theater: buy from the cheater | The buyer cannot tell. The challenger re-runs the job, verifiers sign, the stake is slashed, the buyer is refunded |
| 8 | Payments and jobs pages | Read from chain events, and they follow a reorg |

**In a terminal, if asked:**
- An agent pays a web API by itself: `make e2e-agent` (also a payment that waits for the owner's approval).
- Prompt injection: `make redteam`. A page tells an obedient model to pay somebody else; the runtime refuses, and so does the chain.
- Outages: `make chaos`.

**Say it unasked:** unaudited, testnet only. The verifiers are run by us. The compute jobs run a small untrained test model, not an LLM.
No real LLM has driven the agent yet.
