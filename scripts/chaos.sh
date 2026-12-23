#!/usr/bin/env bash
# Phase 9b chaos suite (`make up` + `make up-gasless`): RPC, Redis and Postgres outages, a facilitator and a worker
# killed mid-work, a stalled chain and a reorg, with an agent paying and a buyer ordering jobs all along (ADR-056).
# Uses a private Anvil (:18546), a throwaway database, Redis DB 11 and its own service processes behind cuttable
# proxies: the shared containers and the shared chain are not touched. Report: e2e-out/chaos-31337.json
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
env_file="$root/.env"; [[ -f "$env_file" ]] || env_file="$root/.env.example"
set -a; source "$env_file"; set +a
export PATH="$root/.venv/bin:$HOME/.foundry/bin:$HOME/.local/bin:$PATH"
export GATE_INDEXER_PORT=18055
source "$root/scripts/lib/private-chain.sh"
(cd "$root/packages/contracts" && PHASE4_MERCHANT=0x00000000000000000000000000000000004E2C4a \
  forge script script/Phase4X402.s.sol --rpc-url "$rpc" --broadcast --slow -q --gas-estimate-multiplier 300)
set -a; source "$out/phase4-env.txt"; source "$out/phase6-env.txt"; set +a
export ANVIL_FACILITATOR_KEY="${ANVIL_FACILITATOR_KEY:-0x47e179ec197488593b187f80a00eb0da91f1b9d0b13f8733639f19c30a34926a}"
logs="$root/e2e-out"; mkdir -p "$logs"; rm -f "$logs"/chaos-agentrail_*.log
cd "$root"
python -m scripts.chaos --rpc "$rpc" --redis "redis://127.0.0.1:${AGENTRAIL_REDIS_PORT:-16380}" \
  --logs "$logs" --out "$logs/chaos-31337.json" --only "${1:-}" \
  || { echo "chaos: FAILED (logs: $logs/chaos-agentrail_*.log)" >&2; exit 1; }
echo "chaos: OK (0 lost payments, 0 lost jobs); report: $logs/chaos-31337.json"
