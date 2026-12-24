# Runbooks

What to check and do when something is down. Behaviour comes from ADR-056 and is tested by `make chaos`; ports and names are the local
stack's (CLAUDE.md). **Rule for every case: do not repeat a payment by hand.** A signed payment settles at most once, and the services finish or
expire what is open by themselves.

Health at a glance:

```bash
docker compose ps
curl -s localhost:18402/health   # facilitator: postgres, redis, chain, signer balance (503 if one is down)
curl -s localhost:18402/metrics  # agentrail_x402_payments{status=..}, .._reconciled_total, .._reopened_total
curl -s localhost:18020/health   # worker: queueLag, consumers
curl -s localhost:18050/v1/status # indexer: asOf (last block), lag, lastRollback
```

## RPC node down
- **Signs:** facilitator `/health` shows `"chain": false`; paid routes answer 500; indexer logs `step_failed`.
- **Effect:** nobody is charged. Agents keep the amount reserved until the authorization expires (60 s). Jobs wait, up to their deadline.
- **Do:** restore the node or change the `*_RPC_URL` settings and restart. Services reconnect alone; the indexer waits up to 30 s between tries.
- **Done when:** facilitator `/health` is 200, indexer `lag` is 0, worker `queueLag` is 0.

## Redis down
- **Signs:** paid routes answer 500; worker logs `consumer ..: ConnectionError, trying again`.
- **Effect:** no payment starts (replay locks and the signer lock live there). Running jobs are taken over after `WORKER_CLAIM_IDLE_MS` (30 s).
  The sponsor signs nothing and the bundler accepts no new ops (ADR-058); ops already accepted are still sent.
- **Do:** restart Redis **with its volume** (append-only file). It holds job inputs: if it comes back empty, open jobs miss their deadline
  and buyers reclaim their escrow, the sponsor has forgotten its limits and cooldowns, and bans of the bundler are gone.
- **Done when:** worker `/health` lists its consumers. Reconciliation resumes within 30 s (an old lock may have to expire).

## Postgres down
- **Signs:** facilitator `/health` shows `"postgres": false`; `/settle` answers 500; the console shows the index as offline.
- **Effect:** no settlement starts: a payment is stored before it is sent.
- **Do:** restart it with its volume. The index can always be rebuilt from the chain; the facilitator's `x402_payments` cannot, so restore a backup
  of it before starting the facilitator on an empty database.

## Facilitator crashed
- **Effect:** payments it had sent stay `submitted` and are finished after the restart from the chain. New ones answer 500.
- **Do:** restart it. If it was killed while sending, new settlements wait up to 30 s for the old signer lock. Never start a second
  service with the same signer key outside this Redis: the nonce lock is there.
- **Done when:** `agentrail_x402_payments{status="submitted"}` and `{status="settling"}` go back to 0.

## Payments stay pending
- **Signs:** `submitted` does not fall; clients see `settlement_pending`.
- **Check:** does the chain produce blocks; does the signer have ETH (`signerBalanceWei`); is the fee cap (`FACILITATOR_MAX_FEE_PER_GAS_WEI`) below the market.
- **Effect:** after 6 attempts nothing more is sent. The payment settles if a transaction still lands and fails when its authorization expires.

## Reorg
- **Signs:** facilitator logs `settlement_dropped_by_reorg`; indexer `lastRollback`; worker logs `its receipt is gone from the chain`.
- **Effect:** settlements, receipts and finalizations are sent again. A settlement whose authorization has expired becomes `failed`: that
  resource was served unpaid.
- **Do:** nothing, unless `failed` payments with reason `invalid_exact_evm_payload_authorization_valid_before` pile up: then require more block depth before serving.

## Worker, verifier or challenger does not start: sandbox
- **Signs:** `no image ..` or `the docker command is not installed`; `answers differently for ..` after an update; running jobs log `SandboxUnavailable`.
- **Effect:** no job runs. Jobs already accepted wait and use up no attempt; past their deadline buyers reclaim their escrow.
- **Do:** start Docker, then `make sandbox-image`, then restart the service. Don't switch to `process` to get going: jobs would share the host's
  network and files.
- **Done when:** the log says `sandbox: a container per job`.

## Worker crashed
- **Effect:** its jobs are taken over by another worker of the provider, or by itself after the restart (after 30 s idle). A receipt that was already
  sent is recognized by re-running the model.
- **Do:** restart it before the jobs' deadlines (15 minutes by default). A missed deadline returns the escrow to the buyer and counts in the provider's `missed`.
- **Challenge open?** Restart it first: it collects the verifiers' attestations for its defence only while it runs (ADR-048).

## Agent refuses with `risk_unreconciled_payments`
- **Meaning:** three payments have an unknown outcome, so it stops (ADR-040).
- **Do:** repair the service first, wait until the authorizations have expired, then run `agentrail-agent reconcile`.

## Email from the outside monitor: the live console is down
- **What it watches:** UptimeRobot (free plan) asks `https://agentrail-console.vercel.app/api/index/status` every 5 minutes. That covers Vercel, the
  tunnel, the gateway and the indexer; not the facilitator, sponsor, bundler or compute services.
- **Usual reason:** the laptop is off or asleep. Pause the monitor before a planned stop.
- **Do:** `make hosting-status`, then `make hosting-up`, `make hosting-open` and `make hosting-compute-up` for what is missing.
- **Done when:** the status URL answers and `lag` is about 64 blocks. After a long pause the indexer needs time to catch up.
