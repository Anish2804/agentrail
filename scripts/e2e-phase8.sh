#!/usr/bin/env bash
# Phase 8a gate (`make up` + `make up-gasless`): the indexer follows real contracts through real reorgs.
# Uses a private Anvil (:18546) forked from the local stack and a throwaway database, both removed at the end: the
# shared chain and the shared index are not touched. Checks: services/indexer/tests/live_gate.py.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
env_file="$root/.env"; [[ -f "$env_file" ]] || env_file="$root/.env.example"
set -a; source "$env_file"; set +a
export PATH="$root/.venv/bin:$HOME/.foundry/bin:$HOME/.local/bin:$PATH"
shared="http://127.0.0.1:${AGENTRAIL_ANVIL_PORT:-18545}"; rpc="http://127.0.0.1:18546"; port=18051
dep="$root/packages/contracts/deployments/31337.json"
[[ "$(cast chain-id --rpc-url "$shared")" == "31337" ]] || { echo "e2e-phase8: not a local Anvil" >&2; exit 1; }
[[ -f "$dep" && "$(cast code "$(python3 -c "import json;print(json.load(open('$dep'))['factory'])")" --rpc-url "$shared")" != "0x" ]] \
  || { echo "e2e-phase8: no deployment (run make up-gasless)" >&2; exit 1; }
if cast chain-id --rpc-url "$rpc" >/dev/null 2>&1; then echo "e2e-phase8: port 18546 is in use" >&2; exit 1; fi
out="$root/packages/contracts/e2e-out"; mkdir -p "$out"
(cd "$root" && uv sync --frozen --quiet)
pg() { docker exec agentrail-postgres psql -q -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-agentrail}" -d "${POSTGRES_DB:-agentrail}" -c "$1"; }
db="agentrail_gate8_$$"
anvil --fork-url "$shared" --port 18546 --chain-id 31337 --hardfork osaka --silent & anvil_pid=$!
cleanup() {
  kill "$anvil_pid" 2>/dev/null || true; wait "$anvil_pid" 2>/dev/null || true
  pg "DROP DATABASE IF EXISTS $db WITH (FORCE)" >/dev/null 2>&1 || true
}
trap cleanup EXIT
for _ in $(seq 50); do cast chain-id --rpc-url "$rpc" >/dev/null 2>&1 && break; sleep 0.2; done
pg "CREATE DATABASE $db"
export DATABASE_URL="postgresql+asyncpg://${POSTGRES_USER:-agentrail}:${POSTGRES_PASSWORD:-agentrail_dev_only}@127.0.0.1:${AGENTRAIL_POSTGRES_PORT:-15433}/$db"
(cd "$root" && alembic -c infra/migrations/alembic.ini upgrade head 2>/dev/null)
(cd "$root/packages/contracts" && forge script script/Phase6Compute.s.sol --rpc-url "$rpc" --broadcast --slow -q \
  --gas-estimate-multiplier 300)
market=$(sed -n 's/^PHASE6_MARKETPLACE=//p' "$out/phase6-env.txt")
: > "$out/phase8-indexer.log"
INDEXER_RPC_URL="$rpc" INDEXER_CHAIN_ID=31337 INDEXER_DATABASE_URL="$DATABASE_URL" INDEXER_PORT=$port INDEXER_INTERVAL_S=0.1 \
INDEXER_SOURCES="$(agentrail-indexer sources --deployment "$dep" --marketplace "$market")" \
  python "$root/services/indexer/tests/live_gate.py" --rpc "$rpc" --api "http://127.0.0.1:$port" --env "$out/phase6-env.txt" \
  --log "$out/phase8-indexer.log" --out "$out/phase8-31337.json" \
  || { echo "e2e-phase8: FAILED (log: $out/phase8-indexer.log)" >&2; tail -5 "$out/phase8-indexer.log" >&2; exit 1; }
echo "e2e-phase8: OK (index equals the contracts, through reorgs and a crash); report: $out/phase8-31337.json"
