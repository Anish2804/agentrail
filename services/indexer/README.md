# AgentRail indexer

Follows the AgentRail contracts, stores their events in Postgres, and serves them to the console. It survives chain
reorganizations: events are tied to block hashes, and every read model is a view over the events (ADR-050).

```bash
make up && make up-gasless && make up-indexer   # http://127.0.0.1:18050
curl -s http://127.0.0.1:18050/v1/status
curl -N http://127.0.0.1:18050/v1/stream        # live events, rollbacks and new blocks
make e2e-indexer                                # gate: compares the index with the contracts through real reorgs
```

| Endpoint | Answer |
|---|---|
| `/v1/status` | indexed block, lag, last rollback |
| `/v1/accounts`, `/v1/accounts/{address}` | accounts; one account with pause state, agent sessions and spend caps |
| `/v1/jobs`, `/v1/jobs/{marketplace}/{jobId}` | compute jobs by buyer, provider or status; one job with its events |
| `/v1/providers` | providers with job counts, earnings and slashes |
| `/v1/events` | all events, newest first; filters `party`, `contract`, `name` |
| `/v1/stream` | server-sent events; `?after=<cursor>` or `Last-Event-ID` resumes without a gap |

Lists are paged with `limit` and `before=<seq>`. Amounts are base units as strings. `asOf` is the block an answer is true at.

**Stream clients:** apply `event` messages; on `rollback`, drop every event above `toBlock`. That is all that is needed to
stay equal to the index.

Settings: `INDEXER_RPC_URL`, `INDEXER_CHAIN_ID` (31337 or 84532), `INDEXER_DATABASE_URL`, `INDEXER_SOURCES` (print it with
`agentrail-indexer sources --deployment packages/contracts/deployments/<chainId>.json --marketplace 0x...`),
`INDEXER_RANGE_SIZE` (lower it if the RPC provider limits `eth_getLogs`).
